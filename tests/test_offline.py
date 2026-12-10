"""Offline regression tests (standard library only). No Telegram network calls."""
import asyncio
import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from dataclasses import replace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def telegram_stub():
    """Subset of PTB 22.8 public API sufficient for testing constructed messages."""
    telegram = types.ModuleType('telegram')
    class Obj:
        def __init__(self,*args,**kwargs):
            self.args=args
            for k,v in kwargs.items(): setattr(self,k,v)
    class Button(Obj):
        def __init__(self,text,*args,**kwargs):
            super().__init__(text,*args,**kwargs)
            self.text=text
            self.url=kwargs.get('url')
            self.callback_data=kwargs.get('callback_data')
            self.icon_custom_emoji_id=kwargs.get('icon_custom_emoji_id')
    class Markup:
        def __init__(self,inline_keyboard): self.inline_keyboard=inline_keyboard
    class Entity(Obj):
        BOLD='bold'
        CUSTOM_EMOJI='custom_emoji'
        TEXT_LINK='text_link'
        def __init__(self,type,offset,length,**kwargs):
            super().__init__(type=type, offset=offset,length=length,**kwargs)
    for name in ('BotCommand','BotCommandScopeAllPrivateChats','BotCommandScopeChat','CopyTextButton',
                 'InlineQueryResultArticle','InlineQueryResultsButton','InputTextMessageContent','LinkPreviewOptions','Update',
                 'BotCommandScopeDefault','BotCommandScopeAllGroupChats'):
        setattr(telegram,name,Obj)
    telegram.InlineKeyboardButton=Button
    telegram.InlineKeyboardMarkup=Markup
    telegram.MessageEntity=Entity
    const=types.ModuleType('telegram.constants')
    const.ChatType=types.SimpleNamespace(PRIVATE='private')
    const.ParseMode=types.SimpleNamespace(HTML='HTML')
    err=types.ModuleType('telegram.error')
    class TelegramError(Exception): pass
    err.TelegramError=TelegramError
    ext=types.ModuleType('telegram.ext')
    for name in ('Application','ApplicationBuilder','CallbackQueryHandler','ChosenInlineResultHandler',
                 'CommandHandler','ContextTypes','InlineQueryHandler','MessageHandler'):
        setattr(ext,name,Obj)
    ext.filters=types.SimpleNamespace(COMMAND='COMMAND')
    sys.modules.update({'telegram':telegram,'telegram.constants':const,'telegram.error':err,'telegram.ext':ext})


try:
    import telegram
except ModuleNotFoundError:
    telegram_stub()

import main
from storage import Store


class OfferTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.temp.name)/'test.sqlite3')
        await self.store.open()
        self.offer,_=await self.store.create(
            buyer_id=123456789, item_title='Snoop Dogg #172589',
            gift_url='https://t.me/nft/SnoopDogg-172589',
            amount='1000', currency='STARS', duration_hours=6,
            gift_name='SnoopDogg', buyer_username='offer_creator',
            language='RU')

    async def asyncTearDown(self):
        await self.store.close()
        self.temp.cleanup()

    async def test_language_storage(self):
        self.assertIsNone(await self.store.get_user_language(123456789))
        await self.store.set_user_language(123456789,'ru')
        self.assertEqual(await self.store.get_user_language(123456789),'ru')
        await self.store.set_user_language(123456789,'en')
        self.assertEqual(await self.store.get_user_language(123456789),'en')

    async def test_team_members_do_not_gain_admin_permissions(self):
        await self.store.add_team_member(987654321)
        self.assertTrue(await self.store.is_team_member(987654321))
        upd=types.SimpleNamespace(effective_user=types.SimpleNamespace(id=987654321))
        registry=types.SimpleNamespace(get=lambda user_id: asyncio.sleep(0, result=None))
        context=types.SimpleNamespace(application=types.SimpleNamespace(bot_data={'store':self.store,'promo_registry':registry}), bot=types.SimpleNamespace())
        self.assertTrue(await main.can_create_offer(upd,context))
        self.assertFalse(await main.admin_only(upd))

    async def test_inline_offer_unchanged_and_buttons_are_callbacks(self):
        body, entities=main.offer_message_with_entities(self.offer)
        self.assertIn('Предложение на ваш подарок',body)
        self.assertIn('ещё 24 часа',body)
        self.assertIn('1000',body)
        self.assertTrue(any(e.type=='custom_emoji' and e.custom_emoji_id=='5897792062291449826' for e in entities))
        keyboard=main.offer_keyboard(self.offer)
        self.assertEqual([b.text for b in keyboard.inline_keyboard[0]],['Отклонить','Принять'])
        self.assertTrue(all(b.callback_data and not b.url for b in keyboard.inline_keyboard[0]))

    async def test_accept_link_is_originator(self):
        status, accepted=await self.store.act(self.offer.id,445566,'ACCEPTED')
        self.assertEqual(status,'OK')
        text,markup=main.inline_status_content(accepted)
        self.assertIn('успешно продан!',text)
        self.assertIn('Подарок:',text)
        self.assertIn('#172,589', text)
        self.assertIn('Передайте ваш подарок менеджеру для зачисления', text)
        self.assertNotIn('Предложенная цена:',text)
        self.assertEqual(text.count('\n\n'), 1)
        self.assertIn('6032644646587338669',text)
        self.assertIn('5897792062291449826',text)
        button=markup.inline_keyboard[0][0]
        self.assertEqual(button.url,'tg://send_gift?to=GiftManager_bank')
        self.assertEqual(button.icon_custom_emoji_id,'6035084557378654059')
        plain=main.plain_status_keyboard(markup)
        self.assertEqual(plain.inline_keyboard[0][0].text, '👤 Передать')
        self.assertEqual(plain.inline_keyboard[0][0].url,button.url)

    async def test_accept_gram_has_diamond_not_star(self):
        _,accepted=await self.store.act(self.offer.id,445566,'ACCEPTED')
        other=replace(accepted,currency='GRAM',amount='3')
        text,_=main.inline_status_content(other)
        self.assertIn('6007983438294949171',text)
        self.assertNotIn('5897792062291449826',text)
        self.assertEqual(text.count('\n\n'),1)

    async def test_no_username_fallback_to_buyer_id(self):
        offer=replace(self.offer,buyer_username='')
        self.assertEqual(main.buyer_profile_url(offer),'tg://user?id=123456789')

    async def test_declined_currency_specific_emoji(self):
        result, declined=await self.store.act(self.offer.id,445566,'DECLINED')
        self.assertEqual(result,'OK')
        text,keyboard=main.inline_status_content(declined)
        self.assertIsNone(keyboard)
        self.assertIn('Предложение отклонено',text)
        self.assertIn('Получатель отказался',text)
        self.assertIn('5774077015388852135',text)
        other=replace(declined,currency='GRAM',amount='2')
        text,_=main.inline_status_content(other)
        self.assertIn('6007983438294949171',text)
        self.assertIn('2 GRAM',text)

    async def test_cannot_accept_own_offer(self):
        result,_=await self.store.act(self.offer.id,self.offer.buyer_id,'ACCEPTED')
        self.assertEqual(result,'FORBIDDEN')


class PackagingTests(unittest.TestCase):
    def test_no_web_server_or_browser_dependencies(self):
        s=(ROOT/'main.py').read_text()
        self.assertNotIn('web_server',s)
        self.assertNotIn('Mini App',s)
        self.assertNotIn('WebAppInfo',s)
        self.assertNotIn('startapp=',s)
        self.assertNotIn('aiohttp',(ROOT/'requirements.txt').read_text())
        self.assertFalse((ROOT/'web').exists())

if __name__=='__main__': unittest.main()

class MirrorAdminIsolationTests(unittest.IsolatedAsyncioTestCase):
    def test_each_application_has_its_own_admin_id(self):
        first = types.SimpleNamespace(bot_data={'admin_id': 111111})
        second = types.SimpleNamespace(bot_data={'admin_id': 222222})
        self.assertEqual(main.get_admin_id(first), 111111)
        self.assertEqual(main.get_admin_id(second), 222222)

    async def test_admin_check_uses_the_current_mirror_application(self):
        first = types.SimpleNamespace(bot_data={'admin_id': 111111})
        second = types.SimpleNamespace(bot_data={'admin_id': 222222})
        update = types.SimpleNamespace(effective_user=types.SimpleNamespace(id=111111))
        first_context = types.SimpleNamespace(application=first)
        second_context = types.SimpleNamespace(application=second)
        self.assertTrue(await main.admin_only(update, first_context))
        self.assertFalse(await main.admin_only(update, second_context))
