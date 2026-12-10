import unittest
import test_offline  # imports stub Telegram when python-telegram-bot is not installed
import main

class TestAdminVisualPreview(unittest.TestCase):
    def test_stars_exact(self):
        text=main._plain(main.test_accepted_text('STARS'))
        self.assertEqual(text, '<b>🎁Подарок: <u>Snoop Dogg #172,589</u> — успешно продан!\n\nПередайте ваш подарок менеджеру для зачисления ⭐️</b>')
        rich=main.test_accepted_text('STARS')
        self.assertIn('5897792062291449826',rich)
        self.assertNotIn('6007983438294949171',rich)
    def test_gram_exact(self):
        text=main._plain(main.test_accepted_text('GRAM'))
        self.assertEqual(text, '<b>🎁Подарок: <u>Snoop Dogg #172,589</u> — успешно продан!\n\nПередайте ваш подарок менеджеру для зачисления 💎</b>')
        rich=main.test_accepted_text('GRAM')
        self.assertIn('6007983438294949171',rich)
        self.assertNotIn('5897792062291449826',rich)
    def test_keyboard_callbacks(self):
        k=main.test_preview_keyboard('STARS')
        self.assertEqual([b.text for b in k.inline_keyboard[0]],['Отклонить','Принять'])
        self.assertEqual(k.inline_keyboard[0][1].callback_data,'testdemo:STARS:accept')
