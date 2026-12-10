"""Offline flow: /offer, language suffix, inline chat picker and second account."""
import asyncio
import types
import unittest
from unittest.mock import AsyncMock

import test_offline  # supplies Telegram stubs if PTB is not installed
import main


class OfferInlineWorkflowTests(test_offline.OfferTests):
    def _fake_update_and_context(self, args):
        author = types.SimpleNamespace(id=main.ADMIN_ID, username='offer_creator', first_name='Tester')
        message = types.SimpleNamespace(reply_text=AsyncMock())
        bot = types.SimpleNamespace(
            get_me=AsyncMock(return_value=types.SimpleNamespace(username='NewOffersBot')),
            send_message=AsyncMock(return_value=types.SimpleNamespace(entities=())),
        )
        context = types.SimpleNamespace(
            args=list(args), bot=bot,
            application=types.SimpleNamespace(bot_data={
                'store': self.store, 'settings': types.SimpleNamespace(offer_hours=6),
            }),
        )
        update = types.SimpleNamespace(
            effective_user=author,
            effective_message=message,
            effective_chat=types.SimpleNamespace(type='private'),
        )
        return update, context

    async def test_offer_default_ru_even_after_english_start(self):
        await self.store.set_user_language(main.ADMIN_ID, 'en')
        update, context = self._fake_update_and_context([
            't.me/nft/SnoopDogg-172589', '1000', 'stars'
        ])
        await main.offer_command(update, context)
        self.assertEqual(context.bot.send_message.await_count, 1)
        offers = await self.store.list_buyer(main.ADMIN_ID)
        created = offers[0]
        self.assertEqual(created.language, 'RU')
        self.assertEqual(created.currency, 'STARS')
        self.assertEqual(created.amount, '1000')
        self.assertEqual(created.gift_url, 'https://t.me/nft/SnoopDogg-172589')
        original_preview = context.bot.send_message.await_args.kwargs
        self.assertIn('Предложение на ваш подарок', original_preview['text'])
        self.assertEqual([b.text for b in original_preview['reply_markup'].inline_keyboard[0]], ['Отклонить','Принять'])
        self.assertTrue(update.effective_message.reply_text.called)
        confirmation = update.effective_message.reply_text.await_args.kwargs
        rows = confirmation['reply_markup'].inline_keyboard
        self.assertEqual(rows[0][0].switch_inline_query, created.id)
        self.assertIn(f'@NewOffersBot {created.id}', update.effective_message.reply_text.await_args.args[0])

        # The second account can receive the inline result selected by the author.
        answer = AsyncMock()
        inline_query = types.SimpleNamespace(
            from_user=update.effective_user, query=created.id, answer=answer,
        )
        await main.inline_query(types.SimpleNamespace(inline_query=inline_query), context)
        result = answer.await_args.args[0][0]
        self.assertEqual(result.id, created.id)
        self.assertEqual([b.callback_data for b in result.reply_markup.inline_keyboard[0]],
                         [f'dec:decline:{created.id}', f'dec:accept:{created.id}'])
        self.assertEqual(answer.await_args.kwargs['is_personal'], True)
        status, accepted = await self.store.act(created.id, 987666555, 'ACCEPTED')
        self.assertEqual(status, 'OK')
        self.assertEqual(accepted.seller_id, 987666555)

    async def test_language_suffixes_and_both_currencies(self):
        for arg_lang, currency in (('EN','GRAM'), ('RU','STARS'), ('en','stars'), ('ru','gram')):
            with self.subTest(lang=arg_lang, currency=currency):
                update, context = self._fake_update_and_context([
                    'https://t.me/nft/ViceCream-15053', '2', currency, arg_lang
                ])
                await main.offer_command(update, context)
                created_id = context.bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data.rsplit(':',1)[-1]
                created = await self.store.get(created_id)
                self.assertEqual(created.language, arg_lang.upper())
                self.assertEqual(created.currency, currency.upper())
                expected = 'Offer for your gift' if arg_lang.upper() == 'EN' else 'Предложение на ваш подарок'
                self.assertIn(expected, context.bot.send_message.await_args.kwargs['text'])

    async def test_inline_denies_other_accounts_as_senders(self):
        author = types.SimpleNamespace(id=555666777, username='test2', first_name='Second')
        q = types.SimpleNamespace(from_user=author, query=self.offer.id, answer=AsyncMock())
        context = types.SimpleNamespace(application=types.SimpleNamespace(bot_data={'store':self.store}), bot=types.SimpleNamespace())
        await main.inline_query(types.SimpleNamespace(inline_query=q),context)
        self.assertEqual(q.answer.await_args.args[0], [])

if __name__ == '__main__':
    unittest.main()
