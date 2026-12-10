from __future__ import annotations

# ==============================================================================
# Imports and shared constants
# ==============================================================================
import logging, secrets, time
from datetime import datetime
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.constants import ParseMode
from telegram.error import InvalidToken, NetworkError, RetryAfter, TelegramError
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
from .runtime import Runtime

log=logging.getLogger('mirror.builder')
MAIN='main'; CREATE='create'; MY='my'; GUIDE='guide'; SUPPORT='support'; ADMIN='admin'

# ------------------------------------------------------------------------------
# Telegram keyboards and navigation
# ------------------------------------------------------------------------------
def menu(admin=False):
    rows=[[InlineKeyboardButton('➕ Создать собственное зеркало',callback_data=CREATE)],
          [InlineKeyboardButton('🤖 Мои зеркала',callback_data=MY)],
          [InlineKeyboard('📖 Инструкция',callback_data=GUIDE),InlineKeyboard('🆘 Поддержка',callback_data=SUPPORT)]]
    if admin: rows.append([InlineKeyboardButton('🛠 Админ-панель',callback_data=ADMIN)])
    return InlineKeyboardMarkup(rows)

def back(): return InlineKeyboardMarkup([[InlineKeyboardButton('⬅️ В главное меню',callback_data=MAIN)]])

def admin_kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton('📊 Статистика',callback_data='a:stats')],
      [InlineKeyboardButton('👥 Пользователи',callback_data='a:users:0'),InlineKeyboardButton('🤖 Все зеркала',callback_data='a:mirrors:0')],
      [InlineKeyboardButton('🟢 Активные',callback_data='a:active:0'),InlineKeyboardButton('⛔ Заблокированные',callback_data='a:blocked:0')],
      [InlineKeyboardButton('🔎 Поиск по ID / username',callback_data='a:search')],
      [InlineKeyboardButton('⬅️ Назад',callback_data=MAIN)]])

# ------------------------------------------------------------------------------
# User-facing constructor handlers
# ------------------------------------------------------------------------------
async def start(update:Update, context:ContextTypes.DEFAULT_TYPE):
    u=update.effective_user; reg=context.application.bot_data['registry']; reg.upsert_user(u)
    # A fresh /start always returns the user to a clean navigation state.
    context.user_data.pop('await_token', None)
    context.user_data.pop('admin_search', None)
    context.user_data.pop('block_target', None)
    row=reg.user(u.id)
    if row['is_blocked']:
        await update.effective_message.reply_text(f'Доступ ограничен. Причина: {row["block_reason"] or "не указана"}')
        return
    await update.effective_message.reply_text('Добро пожаловать в конструктор зеркал!\n\nЗдесь вы можете подключить собственную копию инструмента.',reply_markup=menu(u.id==context.application.bot_data['cfg'].admin_id))

# ------------------------------------------------------------------------------
# Callback router: user menu first, ADMIN_ID-guarded admin panel second
# ------------------------------------------------------------------------------
async def callbacks(update:Update, context:ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    cfg = context.application.bot_data['cfg']
    reg = context.application.bot_data['registry']
    rt = context.application.bot_data['runtime']
    uid = q.from_user.id
    data = q.data or ''

    # Authorization is checked before acknowledging admin callbacks.
    if (data == ADMIN or data.startswith('a:')) and uid != cfg.admin_id:
        await q.answer('Недостаточно прав', show_alert=True)
        return
    await q.answer()
    u=reg.user(uid)
    if u and u['is_blocked'] and uid!=cfg.admin_id:
        await q.edit_message_text(f'Доступ ограничен. Причина: {u["block_reason"] or "не указана"}'); return
    if data==MAIN:
        await q.edit_message_text('Главное меню конструктора:',reply_markup=menu(uid==cfg.admin_id)); return
    if data==CREATE:
        count=len(reg.list_owner(uid)); total=reg.stats()['mirrors']
        if count>=cfg.max_mirrors_per_user or total>=cfg.max_total_mirrors:
            await q.edit_message_text('Лимит зеркал достигнут. Попробуйте позже или обратитесь в поддержку.',reply_markup=back()); return
        context.user_data.pop('admin_search', None)
        context.user_data.pop('block_target', None)
        context.user_data['await_token']=True
        await q.edit_message_text('**Шаг 1.** Откройте официального @BotFather и отправьте команду /newbot.\n\n**Шаг 2.** Укажите название и уникальный username нового бота (он должен оканчиваться на `bot`).\n\n**Шаг 3. Включите Inline Mode (обязательно):** в @BotFather отправьте `/setinline`, выберите нового бота и задайте подсказку, например `Создать предложение`.\n\n**Шаг 4. Включите Inline Feedback (обязательно):** отправьте `/setinlinefeedback`, выберите нового бота и включите обратную связь. Она нужна OOFFERS для отслеживания выбранных inline-предложений.\n\n**Шаг 5.** По желанию настройте фото и описание через `/setuserpic` и `/setdescription`.\n\n**Шаг 6.** Скопируйте API-токен и отправьте его сюда одним сообщением.\n\nНе отправляйте токен никому, кроме этого конструктора. После проверки сообщение будет удалено, если Telegram разрешит удаление. Для отмены нажмите «Отмена».',parse_mode=ParseMode.MARKDOWN,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✖️ Отмена',callback_data='cancelcreate')],[InlineKeyboardButton('⬅️ Меню',callback_data=MAIN)]])); return
    if data=='cancelcreate':
        context.user_data.pop('await_token',None); await q.edit_message_text('Создание отменено.',reply_markup=menu(uid==cfg.admin_id)); return
    if data==GUIDE:
        await q.edit_message_text('1. Откройте @BotFather и выполните /newbot.\n2. Задайте имя и username, заканчивающийся на bot.\n3. Выполните /setinline, выберите бота и задайте подсказку.\n4. Выполните /setinlinefeedback, выберите бота и включите обратную связь. Она нужна для синхронизации статусов inline-предложений.\n5. По желанию настройте фото и описание через /setuserpic и /setdescription.\n6. Отправьте токен конструктору в личном чате.\n7. После проверки получите ссылку на зеркало.',reply_markup=back()); return
    if data==SUPPORT:
        await q.edit_message_text(cfg.support_text,reply_markup=back()); return
    if data==MY:
        mirrors=reg.list_owner(uid)
        if not mirrors: await q.edit_message_text('У вас пока нет зеркал.',reply_markup=back()); return
        lines=['Ваши зеркала:']
        for m in mirrors:
            status='🟢 активно' if m['is_active'] and not m['is_suspended'] else '⏸ приостановлено'
            lines.append(f'• {m["bot_name"]} (@{m["bot_username"]}) — {status}\n  Создан: {datetime.fromtimestamp(m["created_at"]):%d.%m.%Y}\n  https://t.me/{m["bot_username"]}')
        await q.edit_message_text('\n'.join(lines),reply_markup=back(),disable_web_page_preview=True); return
    if data==ADMIN:
        await q.edit_message_text('Административная панель',reply_markup=admin_kb()); return
    if data.startswith('a:'):
        parts=data.split(':'); kind=parts[1]
        if kind=='search':
            context.user_data.pop('await_token', None)
            context.user_data.pop('block_target', None)
            context.user_data['admin_search']=True
            await q.edit_message_text('Отправьте Telegram ID, @username или username зеркала для поиска.')
            return
        if kind=='stats':
            s=reg.stats(); txt=(f'Пользователей: {s["users"]}\nЗеркал: {s["mirrors"]}\nАктивных: {s["active"]}\nПриостановлено: {s["suspended"]}\nЗаблокировано: {s["blocked"]}\nНовых за 24 часа: {s["24h"]}\nЗа 7 дней: {s["7d"]}\nЗа 30 дней: {s["30d"]}')
            await q.edit_message_text(txt,reply_markup=admin_kb()); return
        if kind in ('users','blocked'):
            all_users=reg.all_users(); all_users=[x for x in all_users if (x['is_blocked'] if kind=='blocked' else True)]
            offset=int(parts[2]) if len(parts)>2 else 0; users=all_users[offset:offset+20]
            rows=[]
            for x in users:
                rows.append([InlineKeyboardButton(f'{x["telegram_id"]} @{x["username"] or "—"} · {x["mirror_count"]} зерк.',callback_data=f'a:user:{x["telegram_id"]}')])
            nav=[]
            if offset>0: nav.append(InlineKeyboardButton('⬅️ Назад',callback_data=f'a:{kind}:{max(0,offset-20)}'))
            if offset+20<len(all_users): nav.append(InlineKeyboardButton('Далее ➡️',callback_data=f'a:{kind}:{offset+20}'))
            if nav: rows.append(nav)
            rows.append([InlineKeyboardButton('⬅️ Админ-панель',callback_data=ADMIN)])
            await q.edit_message_text('Пользователи:' if users else 'Список пуст.',reply_markup=InlineKeyboardMarkup(rows)); return
        if kind=='user':
            target=int(parts[2]); x=reg.user(target)
            if not x: await q.edit_message_text('Пользователь не найден.',reply_markup=admin_kb()); return
            ms=reg.list_owner(target); owned=', '.join('@'+m['bot_username'] for m in ms) or '—'; txt=f'ID: {target}\nUsername: @{x["username"]}\nИмя: {x["first_name"]}\nСоздан: {datetime.fromtimestamp(x["created_at"])}\nЗеркал: {len(ms)}\nБоты: {owned}\nСтатус: {"заблокирован" if x["is_blocked"] else "активен"}\nПричина: {x["block_reason"]}'
            action='unblock' if x['is_blocked'] else 'block'
            await q.edit_message_text(txt,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('Разблокировать' if action=='unblock' else 'Заблокировать',callback_data=f'a:{action}:{target}')],[InlineKeyboardButton('Назад',callback_data='a:users:0')]])); return
        if kind=='block':
            target=int(parts[2]); context.user_data.pop('await_token', None); context.user_data.pop('admin_search', None); context.user_data['block_target']=target
            await q.edit_message_text('Отправьте следующим сообщением причину блокировки.'); return
        if kind=='unblock':
            target=int(parts[2]); reg.unblock(target); reg.log(uid,'unblock_user',target,'Разблокировка')
            for m in reg.list_owner(target):
                if not m['suspended_by_admin']:
                    try: await rt.activate(m)
                    except Exception: log.error('Mirror restore failed after unblock: %s',m['id'])
            await q.edit_message_text('Пользователь разблокирован. Зеркала, не отключённые отдельно администратором, восстановлены.',reply_markup=admin_kb()); return
        if kind in ('mirrors','active'):
            all_ms=reg.all_mirrors()
            if kind=='active': all_ms=[m for m in all_ms if m['is_active'] and not m['is_suspended']]
            offset=int(parts[2]) if len(parts)>2 else 0; ms=all_ms[offset:offset+20]
            rows=[]
            for m in ms: rows.append([InlineKeyboardButton(f'@{m["bot_username"]} · {m["id"][:6]}',callback_data=f'a:mirror:{m["id"]}')])
            nav=[]
            if offset>0: nav.append(InlineKeyboardButton('⬅️ Назад',callback_data=f'a:{kind}:{max(0,offset-20)}'))
            if offset+20<len(all_ms): nav.append(InlineKeyboardButton('Далее ➡️',callback_data=f'a:{kind}:{offset+20}'))
            if nav: rows.append(nav)
            rows.append([InlineKeyboardButton('⬅️ Админ-панель',callback_data=ADMIN)])
            await q.edit_message_text('Зеркала:' if ms else 'Зеркал нет.',reply_markup=InlineKeyboardMarkup(rows)); return
        if kind=='mirror':
            mid=parts[2]; m=reg.mirror(mid)
            if not m: await q.edit_message_text('Зеркало не найдено.',reply_markup=admin_kb()); return
            owner=reg.user(m['owner_telegram_id']); last=datetime.fromtimestamp(m['last_activity']) if m['last_activity'] else '—'; txt=f'Бот: @{m["bot_username"]} ({m["bot_name"]})\nBot ID: {m["bot_id"]}\nВладелец: {m["owner_telegram_id"]} @{owner["username"] if owner else ""}\nСоздан: {datetime.fromtimestamp(m["created_at"])}\nСтатус: active={m["is_active"]}, suspended={m["is_suspended"]}\nОбновлений: {m["total_updates"]}\nПоследняя активность: {last}'
            btn='Возобновить' if m['is_suspended'] else 'Приостановить'
            await q.edit_message_text(txt,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(btn,callback_data=f'a:toggle:{mid}')],[InlineKeyboardButton('Удалить регистрацию',callback_data=f'a:delete:{mid}')],[InlineKeyboardButton('История действий',callback_data=f'a:logs:{mid}')],[InlineKeyboardButton('Назад',callback_data='a:mirrors:0')]])); return
        if kind=='logs':
            mid=parts[2]; rows=reg.db.execute('SELECT * FROM admin_logs WHERE target_id=? ORDER BY created_at DESC LIMIT 15',(mid,)).fetchall()
            txt='История действий:\n'+'\n'.join(f'{datetime.fromtimestamp(r["created_at"])} · {r["action"]}: {r["description"]}' for r in rows) if rows else 'История пуста.'
            await q.edit_message_text(txt,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('Назад',callback_data=f'a:mirror:{mid}')]])); return
        if kind=='toggle':
            mid=parts[2]; m=reg.mirror(mid)
            owner=reg.user(m['owner_telegram_id'])
            if m['is_suspended'] and owner and owner['is_blocked']:
                await q.edit_message_text('Владелец заблокирован. Сначала разблокируйте пользователя.',reply_markup=admin_kb()); return
            if m['is_suspended']:
                reg.update_status(mid,active=True,suspended=False,admin=False)
                try: await rt.activate(reg.mirror(mid))
                except Exception: reg.update_status(mid,active=False); await q.edit_message_text('Не удалось восстановить webhook. Проверьте логи.',reply_markup=admin_kb()); return
            else:
                await rt.stop(mid); reg.update_status(mid,active=False,suspended=True,admin=True)
            reg.log(uid,'toggle_mirror',mid,'Переключение статуса'); await q.edit_message_text('Статус зеркала изменён.',reply_markup=admin_kb()); return
        if kind=='delete':
            mid=parts[2]
            await q.edit_message_text('Удалить регистрацию зеркала и все его локальные данные? Это действие необратимо.',reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('Да, удалить',callback_data=f'a:delete_confirm:{mid}')],[InlineKeyboardButton('Отмена',callback_data=f'a:mirror:{mid}')]])); return
        if kind=='delete_confirm':
            mid=parts[2]; await rt.stop(mid); reg.delete_mirror(mid); reg.log(uid,'delete_mirror',mid,'Удалена регистрация')
            import shutil
            shutil.rmtree(cfg.data_dir/'mirrors'/mid,ignore_errors=True)
            await q.edit_message_text('Регистрация и локальные данные зеркала удалены.',reply_markup=admin_kb()); return

# ------------------------------------------------------------------------------
# Secure token onboarding and mirror provisioning
# ------------------------------------------------------------------------------
async def _token_message_impl(update:Update, context:ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get('await_token'): return
    cfg=context.application.bot_data['cfg']; reg=context.application.bot_data['registry']; rt=context.application.bot_data['runtime']; u=update.effective_user; msg=update.effective_message
    if not msg or msg.chat.type != 'private':
        return
    # Delete the incoming message immediately so the token does not remain in chat.
    try:
        await msg.delete()
    except TelegramError:
        log.warning('Could not delete a private token-submission message')

    # A short cooldown limits accidental repeated Bot API token checks.
    now=time.monotonic()
    attempts=context.application.bot_data.setdefault('last_token_attempt', {})
    last_attempt = attempts.get(u.id)
    if last_attempt is not None and now - last_attempt < 8:
        await msg.reply_text('Подождите несколько секунд перед следующей проверкой токена.')
        return
    attempts[u.id]=now
    user_row=reg.user(u.id)
    if user_row and user_row['is_blocked']:
        context.user_data.pop('await_token',None); await msg.chat.send_message('Ваш аккаунт заблокирован. Создание зеркал недоступно.'); return
    token=(msg.text or '').strip()
    if len(token)>200 or ':' not in token:
        await msg.chat.send_message('Формат токена выглядит неверно. Отправьте токен ещё раз или отмените создание.'); return
    if len(reg.list_owner(u.id))>=cfg.max_mirrors_per_user or reg.stats()['mirrors']>=cfg.max_total_mirrors:
        context.user_data.pop('await_token',None); await msg.chat.send_message('Достигнут лимит зеркал.'); return
    try:
        me = await rt.validate_token(token)
        if (me.id in rt.reserved_bot_ids or
                (me.username or '').lower() in rt.reserved_bot_usernames):
            await msg.chat.send_message('Этот токен принадлежит конструктору или исходному OOFFERS-боту. Используйте токен другого бота.')
            return
        if reg.db.execute('SELECT 1 FROM mirrors WHERE bot_id=?',(me.id,)).fetchone():
            await msg.chat.send_message('Этот бот уже зарегистрирован. Создайте нового бота через @BotFather или обратитесь в поддержку.'); return
        hook_path=secrets.token_urlsafe(24); secret=secrets.token_urlsafe(32)
        mid=reg.add_mirror(u.id,me,rt.encrypt(token),secret,hook_path)
        row=reg.mirror(mid)
        try: await rt.activate(row)
        except Exception:
            try: await rt.stop(mid)
            except Exception: pass
            reg.delete_mirror(mid)
            import shutil
            shutil.rmtree(cfg.data_dir/'mirrors'/mid,ignore_errors=True)
            log.error('Mirror activation failed; registration rolled back')
            await msg.chat.send_message('Бот проверен, но webhook не удалось активировать. Регистрация отменена, можно повторить попытку позже.'); return
        context.user_data.pop('await_token',None)
        await msg.chat.send_message(f'✅ Зеркало успешно активировано!\n\nНазвание: {me.first_name}\nUsername: @{me.username}\nСсылка: https://t.me/{me.username}\n\nТеперь бот работает через общую инфраструктуру конструктора.',disable_web_page_preview=True)
    except InvalidToken:
        await msg.chat.send_message('Токен недействителен. Проверьте его в @BotFather и отправьте правильный токен ещё раз.')
    except (NetworkError, RetryAfter):
        await msg.chat.send_message('Telegram временно недоступен или ограничил запросы. Подождите и отправьте токен ещё раз.')
    except TelegramError:
        await msg.chat.send_message('Telegram вернул ошибку при проверке токена. Попробуйте позже или отправьте токен повторно.')
    except Exception:
        log.error('Unexpected mirror creation failure')
        await msg.chat.send_message('Не удалось создать зеркало из-за внутренней ошибки. Попробуйте позже.')

async def token_message(update:Update, context:ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get('await_token'): return
    lock=context.application.bot_data['creation_lock']
    async with lock:
        await _token_message_impl(update,context)

# ------------------------------------------------------------------------------
# Admin-only text input handlers (search and block reason)
# ------------------------------------------------------------------------------
async def admin_search_message(update:Update, context:ContextTypes.DEFAULT_TYPE):
    if not context.user_data.pop('admin_search',False): return
    cfg=context.application.bot_data['cfg']
    if update.effective_user.id!=cfg.admin_id: return
    reg=context.application.bot_data['registry']; term=(update.effective_message.text or '').strip().lstrip('@')
    users=reg.db.execute('SELECT * FROM users WHERE CAST(telegram_id AS TEXT)=? OR lower(username)=lower(?) OR lower(first_name) LIKE lower(?) LIMIT 10',(term,term,f'%{term}%')).fetchall()
    mirrors=reg.db.execute('SELECT * FROM mirrors WHERE CAST(bot_id AS TEXT)=? OR lower(bot_username)=lower(?) LIMIT 10',(term,term)).fetchall()
    rows=[]
    for u in users: rows.append([InlineKeyboardButton(f'Пользователь {u["telegram_id"]} @{u["username"]}',callback_data=f'a:user:{u["telegram_id"]}')])
    for m in mirrors: rows.append([InlineKeyboardButton(f'Зеркало @{m["bot_username"]}',callback_data=f'a:mirror:{m["id"]}')])
    rows.append([InlineKeyboardButton('⬅️ Админ-панель',callback_data=ADMIN)])
    await update.effective_message.reply_text('Результаты поиска:' if users or mirrors else 'Ничего не найдено.',reply_markup=InlineKeyboardMarkup(rows))

async def block_reason(update:Update, context:ContextTypes.DEFAULT_TYPE):
    target=context.user_data.pop('block_target',None)
    if not target: return
    cfg=context.application.bot_data['cfg']
    if update.effective_user.id!=cfg.admin_id: return
    reason=(update.effective_message.text or '').strip()[:500] or 'Причина не указана'
    reg=context.application.bot_data['registry']; rt=context.application.bot_data['runtime']
    reg.block(target,reason); reg.log(cfg.admin_id,'block_user',target,reason)
    for m in reg.list_owner(target):
        try:
            await rt.stop(m['id'])
        except Exception:
            log.exception('Could not fully stop blocked user mirror %s', m['id'])
    try: await context.bot.send_message(target,f'Ваш доступ к конструктору заблокирован. Причина: {reason}')
    except TelegramError: pass
    await update.effective_message.reply_text('Пользователь заблокирован, все его зеркала приостановлены.')

# ------------------------------------------------------------------------------
# Builder Application factory
# ------------------------------------------------------------------------------
async def cancel_command(update:Update, context:ContextTypes.DEFAULT_TYPE):
    context.user_data.pop('await_token',None)
    context.user_data.pop('admin_search',None)
    context.user_data.pop('block_target',None)
    await update.effective_message.reply_text('Текущее действие отменено.',reply_markup=menu(update.effective_user.id==context.application.bot_data['cfg'].admin_id))

async def unknown(update,context): return

def build_builder(cfg, registry, runtime):
    app=Application.builder().token(cfg.builder_token).build()
    import asyncio
    app.bot_data.update(cfg=cfg,registry=registry,runtime=runtime,creation_lock=asyncio.Lock())
    app.add_handler(CommandHandler('start',start))
    app.add_handler(CommandHandler('cancel',cancel_command))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,block_reason),group=0)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,token_message),group=1)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,admin_search_message),group=2)
    return app
