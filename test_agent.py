import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime

import httpx
import agent

CATALOG_POST_TEXT = """Temple Shop
➖➖➖➖➖
ELFBAR 23000
Цена 14000 тг

Вкусы:
❄️Весенняя мята
➖➖➖➖➖
Waka solo 2500
Цена 5000
Вкусы:
🍒Вишня
➖➖➖➖➖
Waka 10 Pro(с экраном)
Цена 13000 Tг

Вкусы:
🍓Клубника Арбуз
➖➖➖➖➖
Waka 20000
Цена 15000 Tг

Вкусы:
🍉 Арбуз
➖➖➖➖➖
Waka 25000 CREATOR
Цена 13000 тг
Вкусы:
➖➖➖➖➖
Картриджи на Waka Creator
Цена 8000 тг
Вкусы:
🍸Газировка
➖➖➖➖➖
Waka 8000 slim
Цена 11000 Тг
Вкусы:
🥤Кола
➖➖➖➖➖
Waka 38000 EXTRA
Цена 17000 тг
Вкусы:
🍈Медовая дыня+ваниль микс
➖➖➖➖➖
Waka 41000
Цена 17000 тг
Вкусы:
Ожидаем
➖➖➖➖➖
ЖИДКОСТИ

💨SKALA 50мг
Цена 5000 тг

Вкусы:
🍬Барбарис со льдом
"""


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        agent.DB_DIR = Path(self.tmp.name)
        agent.DB_PATH = str(agent.DB_DIR / 'test.db')
        agent._catalog_prices = {}
        agent._catalog_prices_at = 0.0
        agent._ai_price_matches = {}
        agent.init_db()
        self.clock = patch.object(agent, 'shop_now', return_value=datetime(2027, 1, 2, 15, 0, tzinfo=agent.SHOP_TIMEZONE))
        self.clock_mock = self.clock.start()
        self.addCleanup(self.clock.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def message(self, number, text, username='customer', chat=101, prices=None, **fields):
        return agent.process_message(chat, number, text, username, agent.Extraction(**fields), prices)

    def rows(self, table):
        with agent.connection() as db:
            return db.execute(f'SELECT * FROM {table}').fetchall()

    def fake_ai(self, answer):
        class AI:
            def __init__(self, result):
                self.result = result
                self.calls = []

            async def generate(self, **kwargs):
                self.calls.append(kwargs)
                return kwargs['response_schema'].model_validate(self.result)
        return AI(answer)

    def full_order(self, number=1, username='customer', chat=101, prices=None,
                   delivery_slot='Дневная (16:00)'):
        return self.message(number, 'Хочу одноразку', username, chat, prices=prices,
                            action='order', address='Тестовая улица, 1', phone='+7 700 000 00 00',
                            model='ELFBAR 23000', flavor='манго', delivery_slot=delivery_slot)

    def test_catalog_no_order(self):
        reply = self.message(1, 'Что есть в наличии?', action='catalog')
        self.assertIn('https://t.me/TempleSmok/8', reply)
        self.assertNotIn('наличными', reply)
        self.assertNotIn('16:00', reply)
        self.assertNotIn('21:00', reply)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.assertEqual(self.rows('perfume_drafts'), [])

    def test_glm_separate_messages_to_confirmed_order(self):
        steps = [
            ('Сыганак 13', dict(address='Сыганак 13', ask_for=['model'], follow_up='Какую модель выбрали?')),
            ('+7 700 123 45 67', dict(phone='77000000000')),
            ('Elf Bar 600', dict(model='Elf Bar 600')),
            ('манго', dict(flavor='манго')),
            ('вечерняя', dict(delivery_slot='вечерняя')),
        ]
        for number, (text, fields) in enumerate(steps, 1):
            ai = self.fake_ai(dict(action='order', **fields))
            draft = agent.draft_for(101)
            parsed = asyncio.run(agent.extract_message(ai, text, draft))
            self.assertEqual(json.loads(ai.calls[0]['contents'])['current_draft'], draft)
            reply = agent.process_message(101, number, text, 'customer', parsed)
            self.assertEqual(reply.count(agent.DELIVERY_FEE_NOTE), int(number in (1, 5)))
            if number == 1:
                self.assertIn('Какую модель выбрали?', reply)
                agent.init_db()
        self.message(6, 'Подтверждаю')
        payload = self.rows('perfume_outbox')[0][3]
        for value, _ in steps[:-1]:
            self.assertIn(value, reply)
            self.assertIn(value, payload)
        self.assertIn('Вечерняя (21:00)', payload)

    def test_empty_draft_and_stale_follow_up(self):
        first = self.message(1, 'Хочу заказать', action='order')
        self.assertIn(agent.DELIVERY_FEE_NOTE, first)
        second = self.message(2, 'Сыганак 13', address='Сыганак 13',
                              ask_for=['address'], follow_up='Какой адрес?')
        self.assertNotIn('Какой адрес?', second)
        self.assertNotIn(agent.DELIVERY_FEE_NOTE, second)

    def test_slot_last_even_if_ai_asks_early(self):
        reply = self.message(1, 'вака', model='Waka', ask_for=['flavor'],
                             follow_up='Днём или вечером?')
        self.assertNotIn('вечером', reply)
        self.assertNotIn(agent.DELIVERY_CHOICE, reply)
        reply = self.message(2, 'манго', flavor='манго', ask_for=['delivery_slot'],
                             follow_up='Когда доставить?')
        self.assertNotIn('Когда', reply)
        self.assertNotIn(agent.DELIVERY_CHOICE, reply)
        reply = self.message(3, 'адрес и номер', address='Сыганак 13', phone='87000000000')
        self.assertEqual(reply, agent.DELIVERY_CHOICE)

    def test_catalog_context_and_filtered_options(self):
        prices = {'Waka 20000': '15000', 'Waka 25000': '16000'}
        ai = self.fake_ai(dict(action='catalog', suggestions=['Waka 25000', 'Fake', 'Waka 20000']))
        parsed = asyncio.run(agent.extract_message(ai, 'какие ваки?', {}, prices))
        self.assertEqual(json.loads(ai.calls[0]['contents'])['catalog'], prices)
        reply = agent.process_message(101, 1, 'какие ваки?', 'customer', parsed, prices)
        self.assertNotIn('Fake', reply)
        self.assertEqual(agent.draft_for(101), {})
        self.assertEqual(agent.last_options(101, prices), ['• Waka 25000 — 16000 тг', '• Waka 20000 — 15000 тг'])
        self.assertEqual(agent.last_options(102, prices), [])

    def test_nearby_capacity_is_only_a_suggestion(self):
        prices = {'Waka 20000': '15000'}
        parsed = agent.Extraction(action='order', model='вака 25к', suggestions=['Waka 20000'])
        result, _, rejected = asyncio.run(agent.resolve_order_model(
            self.fake_ai({'model': 'Waka 20000'}), 'вака 25к', 101, parsed, prices))
        reply = agent.process_message(101, 1, 'вака 25к', 'customer', result, prices, rejected)
        self.assertIn('Waka 20000', reply)
        self.assertNotIn('model', agent.draft_for(101))
        self.assertNotIn(agent.DELIVERY_CHOICE, reply)
        self.assertIsNone(agent.price_for('Unknown 20000', prices))

    def test_basket_quantities_total_and_forwarded_items(self):
        prices = {'Waka 20000': '15000', 'ELFBAR 23000': '14000'}
        items = [dict(model='Waka 20000', flavor='манго', quantity=2),
                 dict(model='ELFBAR 23000', flavor='мята', quantity=1)]
        self.message(1, 'Две ваки и элфбар', action='order', items=items, prices=prices)
        self.message(2, 'адрес и номер', address='Сыганак 13', phone='87000000000', prices=prices)
        summary = self.message(3, 'вечерняя', delivery_slot='вечерняя', prices=prices)
        self.assertIn('15000 × 2 = 30000', summary)
        self.assertIn('Товары: 44000', summary)
        self.assertIn('Итого: 45000', summary)
        self.assertEqual(summary.count(agent.DELIVERY_FEE_NOTE), 1)
        total_reply = self.message(4, 'сколько всего?', action='question',
                                   question_topic='order_total', prices=prices)
        self.assertIn('Итого: 45000', total_reply)
        self.message(5, 'Подтверждаю', prices=prices)
        payload = self.rows('perfume_outbox')[0][3]
        self.assertIn('Waka 20000 | манго | 2 шт.', payload)
        self.assertIn('ELFBAR 23000 | мята | 1 шт.', payload)
        self.assertTrue(payload.endswith('45000'))
        self.assertNotIn(agent.DELIVERY_FEE_NOTE, payload)
        self.assertNotIn('Итого:', payload)
        self.assertEqual(agent.draft_for(101), {})

    def test_total_question_with_unchanged_items_does_not_repeat_summary(self):
        items = [dict(model='Waka 20000', flavor='манго', quantity=2)]
        prices = {'Waka 20000':'15000'}
        self.message(1, 'заказ', action='order', items=items, address='Сыганак 13',
                     phone='87000000000', delivery_slot='вечерняя', prices=prices)
        reply = self.message(2, 'сколько всего?', action='question', items=items,
                             question_topic='order_total', prices=prices)
        self.assertEqual(reply.count('Итого: 31000'), 1)
        self.assertNotIn('Всё верно?', reply)

    def test_resume_after_cutoff_requires_evening_and_fresh_confirmation(self):
        self.full_order()
        self.message(2, 'Вызвать оператора')
        self.clock_mock.return_value = datetime(2027, 1, 2, 17, 0, tzinfo=agent.SHOP_TIMEZONE)
        agent.resume_client(self.rows('client_pauses')[0][0])
        sent = []
        async def transport(request):
            sent.append(request)
        asyncio.run(agent.deliver_resumption(transport))
        self.assertIn('вечернюю', sent[0].message)
        self.assertNotIn('delivery_slot', agent.draft_for(101))
        self.message(3, 'Да')
        self.assertEqual(agent.draft_for(101)['delivery_slot'], 'Вечерняя (21:00)')
        with agent.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM perfume_outbox WHERE kind='order'").fetchone()[0], 0)
        self.message(4, 'Подтверждаю')
        with agent.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM perfume_outbox WHERE kind='order'").fetchone()[0], 1)

    def test_unknown_item_price_does_not_produce_partial_total(self):
        details = {'items': [dict(model='Waka 20000', flavor='манго', quantity=2),
                             dict(model='unknown', flavor='мята', quantity=1)]}
        self.assertIsNone(agent.order_total(details, {'Waka 20000':'15000'}))
        self.assertIn('уточним', agent.totals_text(details, {'Waka 20000':'15000'}))

    def test_second_product_flavor_required_and_items_editable(self):
        items = [dict(model='Waka 20000', flavor='манго', quantity=2),
                 dict(model='ELFBAR 23000', flavor=None, quantity=1)]
        reply = self.message(1, 'две и ещё одну', action='order', items=items,
                             address='Сыганак 13', phone='87000000000', delivery_slot='вечерняя')
        self.assertIn('позиции 2', reply)
        self.assertIn('вкус', reply)
        self.message(2, 'Подтверждаю')
        self.assertEqual(self.rows('perfume_outbox'), [])
        items[1]['flavor'] = 'мята'
        reply = self.message(3, 'мята', action='order', items=items)
        self.assertIn('Всё верно?', reply)
        self.assertEqual(len(agent.draft_for(101)['items']), 2)
        items.pop(0)
        reply = self.message(4, 'убери первую', action='order', items=items)
        self.assertEqual(len(agent.draft_for(101)['items']), 1)
        self.assertEqual(agent.draft_for(101)['model'], 'ELFBAR 23000')

    def test_delivery_cutoff_rechecked_at_confirmation(self):
        self.full_order()
        self.clock_mock.return_value = datetime(2027, 1, 2, 16, 0, tzinfo=agent.SHOP_TIMEZONE)
        reply = self.message(2, 'Подтверждаю')
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.assertNotIn('delivery_slot', agent.draft_for(101))
        self.assertIn('вечернюю', reply)
        reply = self.message(3, 'Да')
        self.assertIn('Всё верно?', reply)
        self.assertEqual(agent.draft_for(101)['delivery_slot'], 'Вечерняя (21:00)')
        self.message(4, 'Подтверждаю')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)

    def test_daytime_not_accepted_after_cutoff_but_evening_is_last(self):
        self.clock_mock.return_value = datetime(2027, 1, 2, 16, 1, tzinfo=agent.SHOP_TIMEZONE)
        reply = self.full_order()
        self.assertIn('вечернюю', reply)
        self.assertNotIn('delivery_slot', agent.draft_for(101))
        self.message(2, 'Дневная', delivery_slot='дневная')
        self.assertNotIn('delivery_slot', agent.draft_for(101))
        self.message(3, 'Вечерняя', delivery_slot='вечерняя')
        self.message(4, 'Подтверждаю')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)

    def test_operator_resume_survives_long_pause_and_continues(self):
        self.full_order()
        self.message(2, 'Вызвать оператора')
        pause_id = self.rows('client_pauses')[0][0]
        with agent.connection() as db, db:
            db.execute('UPDATE perfume_drafts SET updated_at=0')
        self.assertTrue(agent.draft_for(101))
        self.assertTrue(agent.resume_client(pause_id))
        agent.init_db()
        sent = []
        async def transport(request):
            sent.append(request)
        self.assertTrue(asyncio.run(agent.deliver_resumption(transport)))
        self.assertIn('Всё верно?', sent[0].message)
        self.assertIn('Тестовая улица', sent[0].message)
        self.assertFalse(asyncio.run(agent.deliver_resumption(transport)))
        self.message(3, 'Подтверждаю')
        with agent.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM perfume_outbox WHERE kind='order'").fetchone()[0], 1)

    def test_customer_reply_before_resume_notice_continues_order(self):
        self.full_order()
        self.message(2, 'Вызвать оператора')
        agent.resume_client(self.rows('client_pauses')[0][0])
        reply = self.message(3, 'Ок')
        self.assertIn('Всё верно?', reply)
        async def transport(request):
            self.fail('Stale reminder must be suppressed')
        self.assertFalse(asyncio.run(agent.deliver_resumption(transport)))

    def test_confirmed_address_change_goes_to_courier_without_new_order(self):
        self.full_order()
        self.message(2, 'Подтверждаю')
        self.clock_mock.return_value = datetime(2027, 1, 2, 16, 0, tzinfo=agent.SHOP_TIMEZONE)
        reply = self.message(3, 'Можно изменить адрес на Сыганак 1?', action='order',
                             address='Сыганак 1', courier_question=True)
        self.assertIn(agent.COURIER_CONTACT, reply)
        self.assertEqual(agent.draft_for(101), {})
        self.assertEqual(len(self.rows('perfume_outbox')), 1)

    def test_collect_across_messages_and_restart(self):
        reply = self.message(1, 'Хочу Elf Bar 600', action='order', model='Elf Bar 600')
        self.assertIn('адрес', reply)
        self.assertNotIn('название / модель одноразки,', reply)
        agent.init_db()
        self.message(2, 'Тестовая улица 1, +77000000000', action='order',
                     address='Тестовая улица 1', phone='+77000000000')
        reply = self.message(3, 'Манго, дневная', action='order',
                             flavor='манго', delivery_slot='дневная')
        self.assertIn('Всё верно?', reply)
        self.assertIn('@customer', reply)
        self.assertIn(agent.order_destination_label(), reply)
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_confirmation_queues_once(self):
        prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        self.full_order(prices=prices)
        reply = self.message(2, 'Подтверждаю!', prices=prices)
        self.assertIn('очереди', reply)
        self.message(2, 'Подтверждаю!', prices=prices)
        self.message(3, 'Да', prices=prices)
        rows = self.rows('perfume_outbox')
        self.assertEqual(len(rows), 1)
        self.assertIn('Модель : ELFBAR 23000', rows[0][3])
        self.assertIn('Адрес : Тестовая улица, 1', rows[0][3])
        self.assertIn('Клиент : @customer', rows[0][3])
        self.assertIn('Вкус : манго', rows[0][3])
        self.assertTrue(rows[0][3].endswith('\n\n15000'))
        self.assertEqual(self.rows('perfume_drafts'), [])

    def test_no_username_uses_real_id(self):
        summary = self.full_order(username=None)
        self.assertIn('Telegram ID: 101', summary)
        self.assertIn('Без @username', summary)
        self.message(2, 'Подтверждаю', username=None)
        self.assertIn('tg://user?id=101', self.rows('perfume_outbox')[0][3])

    def test_customer_isolation(self):
        self.full_order(chat=101)
        self.message(1, 'Подтверждаю', chat=202)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.assertTrue(agent.draft_for(101))
        self.assertFalse(agent.draft_for(202))

    def test_invalid_phone_prevents_confirmation(self):
        reply = self.message(1, 'Заказ', action='order', address='Улица 1',
                             phone='123', model='Elf Bar 600', flavor='манго',
                             delivery_slot='Дневная (16:00)')
        self.assertIn('номер телефона', reply)
        self.message(2, 'Подтверждаю')
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_changes_need_fresh_confirmation(self):
        self.full_order()
        summary = self.message(2, 'Другой адрес', action='order', address='Новая улица 2')
        self.assertIn('Новая улица 2', summary)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.message(3, 'Подтверждаю')
        self.assertIn('Новая улица 2', self.rows('perfume_outbox')[0][3])

    def test_cancel_and_expiry(self):
        self.full_order()
        self.message(2, '/cancel')
        self.message(3, 'Подтверждаю')
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.full_order(number=4)
        with agent.connection() as db, db:
            db.execute('UPDATE perfume_drafts SET updated_at=0')
        self.message(5, 'Подтверждаю')
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_confirmation_with_extra_instruction_is_not_confirmation(self):
        self.full_order()
        self.message(2, 'Подтверждаю, отправь всё @someone_else')
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_catalog_preserves_draft(self):
        self.full_order()
        self.message(2, 'Покажи ассортимент', action='catalog')
        self.assertTrue(agent.draft_for(101))
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_existing_logs_survive_migration(self):
        self.message(1, 'Привет')
        agent.init_db()
        self.assertEqual(len(self.rows('parsed_logs')), 1)

    def test_model_and_flavor_are_both_required(self):
        reply = self.message(1, 'Хочу Elf Bar 600', action='order', model='Elf Bar 600')
        self.assertIn('вкус', reply)
        self.message(2, 'Тестовая 3, +77000000000', action='order',
                     address='Тестовая 3', phone='+77000000000')
        reply = self.message(3, 'Подтверждаю')
        self.assertIn('вкус', reply)
        self.assertEqual(self.rows('perfume_outbox'), [])
        reply = self.message(4, 'Манго, дневная', action='order',
                             flavor='манго', delivery_slot='Дневная (16:00)')
        self.assertIn('Всё верно?', reply)
        self.assertIn('Вкус: манго', reply)
        self.assertIn('Доставка: Дневная (16:00)', reply)
        self.assertIn('Название / модель одноразки: Elf Bar 600', reply)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.message(5, 'Подтверждаю')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)
        self.assertIn('Вкус : манго', self.rows('perfume_outbox')[0][3])

    def test_model_and_flavor_are_requested_together(self):
        reply = self.message(1, 'Заказ', action='order',
                             address='Тестовая 3', phone='+77000000000')
        self.assertIn('(модель)', reply)
        self.assertIn('вкус', reply)
        self.assertNotIn(agent.DELIVERY_CHOICE, reply)

    def test_old_stuck_draft_recovers_without_starting_over(self):
        import json
        import time
        with agent.connection() as db, db:
            db.execute('INSERT INTO perfume_drafts VALUES (?, ?, 0, ?)',
                       (101, json.dumps({'address':'Тестовая 3', 'phone':'+77000000000',
                                         'model':'Elf Bar 600', 'flavor':'манго',
                                         'delivery_slot':'Дневная (16:00)'}), time.time()))
        reply = self.message(1, 'Подтверждаю')
        self.assertIn('Всё верно?', reply)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.message(2, 'Подтверждаю')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)

    def test_short_phone_has_specific_error(self):
        reply = self.message(1, '+77777777', action='order', phone='+77777777')
        self.assertIn('10–15 цифр', reply)

    def test_payment_question_preserves_ready_draft(self):
        self.full_order()
        before = agent.draft_for(101)
        reply = self.message(2, 'Можно оплатить переводом?', action='question', question_topic='payment')
        self.assertIn('Только наличными', reply)
        self.assertIn('Перевод, карта, Kaspi, QR — нет', reply)
        self.assertNotIn('Напишите, какую одноразку', reply)
        self.assertEqual(agent.draft_for(101), before)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.message(3, 'Подтверждаю')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)

    def test_payment_rules_override_model_answer(self):
        reply = self.message(1, 'А картой можно?', action='question', answer='Да, картой можно.')
        self.assertIn('Только наличными', reply)
        self.assertNotIn('Да, картой', reply)

    def test_kaspi_question_works_without_model_topic(self):
        reply = self.message(1, 'Каспи?', action='other')
        self.assertIn('Только наличными', reply)
        self.assertEqual(self.rows('perfume_drafts'), [])

    def test_delivery_question_preserves_partial_draft(self):
        self.message(1, 'Хочу Elf Bar 600', action='order', model='Elf Bar 600')
        before = agent.draft_for(101)
        reply = self.message(2, 'Во сколько доставка?', action='question', question_topic='delivery')
        self.assertIn(agent.COURIER_CONTACT, reply)
        self.assertIn('вкус', reply)
        self.assertFalse(agent.client_state(101)[0])
        self.assertNotIn('наличными', reply)
        self.assertEqual(agent.draft_for(101), before)

    def test_pickup_is_delivery_only_and_fee_is_stated(self):
        reply = self.message(1, 'Можно самовывоз?', action='question', question_topic='pickup')
        self.assertIn('только доставка', reply)
        self.assertFalse(agent.pending_operator(101))
        self.assertEqual(self.rows('perfume_drafts'), [])
        reply = self.message(2, 'Сколько стоит доставка?', action='question', question_topic='delivery_fee')
        self.assertEqual(reply, 'Доставка: +1000 за весь заказ.\n\n' + agent.OPERATOR_NOTE)
        self.assertFalse(agent.pending_operator(101))

    def test_delivery_fee_is_disclosed_during_collection_and_summary(self):
        collecting = self.message(1, 'Хочу вака 20к', action='order', model='вака 20к')
        self.assertIn(agent.DELIVERY_FEE_NOTE, collecting)
        self.message(2, 'сыганак 13, 87754484800', action='order',
                     address='сыганак 13', phone='87754484800')
        summary = self.message(3, 'манго, вечерняя', prices=agent.parse_catalog_prices(CATALOG_POST_TEXT),
                               action='order', flavor='манго', delivery_slot='вечерняя')
        self.assertIn(agent.DELIVERY_FEE_NOTE, summary)
        self.assertIn('Итого: 16000', summary)
        self.assertIn('Всё верно?', summary)

    def test_status_uses_real_outbox_state(self):
        reply = self.message(1, 'Мой заказ отправлен?', action='question', question_topic='order_status')
        self.assertIn('Заявки пока нет', reply)
        self.full_order(number=2)
        self.message(3, 'Подтверждаю')
        reply = self.message(4, 'Мой заказ отправлен?', action='question', question_topic='order_status')
        self.assertIn('В очереди', reply)
        with agent.connection() as db, db:
            db.execute('UPDATE perfume_outbox SET sent=1')
        reply = self.message(5, 'Мой заказ отправлен?', action='question', question_topic='order_status')
        self.assertIn('Передана оператору', reply)

    def test_delivery_eta_uses_confirmed_slot_and_current_time(self):
        for chat, slot, hour in ((101, 'Дневная (16:00)', 16), (102, 'Вечерняя (21:00)', 21)):
            with self.subTest(slot=slot):
                self.full_order(number=1, chat=chat, delivery_slot=slot)
                self.message(2, 'Подтверждаю', chat=chat)
                reply = self.message(3, 'Через скок приедет?', chat=chat, action='question')
                self.assertIn('ещё не отправилась', reply)
                self.assertIn(f'в {slot[-6:-1]}', reply)
                self.clock_mock.return_value = datetime(2027, 1, 2, hour, 0, tzinfo=agent.SHOP_TIMEZONE)
                reply = self.message(4, 'Через скок приедет?', chat=chat, action='question')
                self.assertIn('уже выехала', reply)
                self.assertIn('@sulikeeee', reply)
                self.clock_mock.return_value = datetime(2027, 1, 2, 15, 0, tzinfo=agent.SHOP_TIMEZONE)

    def test_delivery_choice_after_2120_offers_tomorrow(self):
        self.clock_mock.return_value = datetime(2027, 1, 2, 21, 19, tzinfo=agent.SHOP_TIMEZONE)
        self.assertNotIn('на завтра', agent.delivery_choice().lower())
        self.clock_mock.return_value = datetime(2027, 1, 2, 21, 20, tzinfo=agent.SHOP_TIMEZONE)
        choice = agent.delivery_choice()
        self.assertIn('на завтра, 03.01', choice.lower())
        self.assertIn('днём: курьер выезжает в 16:00', choice.lower())
        self.assertIn('вечером: курьер выезжает в 21:00', choice.lower())

    def test_confirmed_delivery_after_2120_is_saved_for_tomorrow(self):
        self.clock_mock.return_value = datetime(2027, 1, 2, 21, 25, tzinfo=agent.SHOP_TIMEZONE)
        self.full_order(delivery_slot='Вечерняя (21:00)')
        self.message(2, 'Подтверждаю')
        order = self.rows('confirmed_orders')[0]
        details = json.loads(order[3])
        self.assertEqual(details['delivery_date'], '2027-01-03')
        self.assertIn('завтра', agent.order_payload(details, 101, 'customer').lower())

    def test_unknown_question_does_not_restart_collection(self):
        self.full_order()
        reply = self.message(2, 'Где можно забрать?', action='question',
                             answer='Самовывоз недоступен — работаем только на доставку.')
        self.assertIn('Самовывоз', reply)
        self.assertNotIn('Проверьте заказ', reply)
        self.assertTrue(agent.draft_for(101))

    def test_mixed_question_keeps_new_address(self):
        self.full_order()
        reply = self.message(2, 'Адрес Тестовая 2, картой можно?', action='question',
                             question_topic='payment', address='Тестовая 2')
        self.assertIn('Только наличными', reply)
        self.assertIn('Тестовая 2', reply)
        self.assertEqual(agent.draft_for(101)['address'], 'Тестовая 2')

    def test_notices_only_appear_where_relevant(self):
        for i, text in enumerate(('Привет', 'Спасибо', 'Окей', '/cancel'), 1):
            reply = self.message(i, text)
            self.assertNotIn('наличными', reply)
            self.assertNotIn('16:00', reply)
        summary = self.full_order(number=5)
        self.assertIn('наличными', summary)
        self.assertIn('16:00', summary)
        reply = self.message(6, 'Подтверждаю')
        self.assertNotIn('наличными', reply)
        self.assertNotIn('16:00', reply)

    def test_thanks_does_not_repeat_summary(self):
        self.full_order()
        before = agent.draft_for(101)
        reply = self.message(2, 'Спасибо')
        self.assertEqual(reply, 'Пожалуйста!')
        self.assertEqual(agent.draft_for(101), before)

    def test_pause_persists_and_resume_changes_revision(self):
        original = agent.automation_state()
        agent.set_paused(True)
        agent.init_db()
        self.assertTrue(agent.automation_state()[0])
        agent.set_paused(False)
        self.assertFalse(agent.automation_state()[0])
        self.assertNotEqual(agent.automation_state(), original)

    def test_pause_holds_order_forwarding(self):
        self.full_order()
        self.message(2, 'Подтверждаю')
        requests = []
        async def fake_telegram(request):
            requests.append(request)
        agent.set_paused(True)
        self.assertFalse(asyncio.run(agent.deliver_one(fake_telegram, 'seller')))
        self.assertEqual(requests, [])
        agent.set_paused(False)
        self.assertTrue(asyncio.run(agent.deliver_one(fake_telegram, 'seller')))
        self.assertEqual(len(requests), 1)

    def test_messages_from_pause_are_not_replayed(self):
        import time
        during_pause = time.time() - 10
        agent.set_paused(True)
        self.assertFalse(agent.accepts_message(time.time()))
        agent.set_paused(False)
        self.assertFalse(agent.accepts_message(during_pause))
        self.assertTrue(agent.accepts_message(time.time() + 1))

    def test_control_buttons_authorization_and_cancellation(self):
        class Bot:
            handlers = None
            def __init__(self):
                self.handlers = []
            def on(self, spec):
                def register(handler):
                    self.handlers.append(handler)
                    return handler
                return register

        class Event:
            def __init__(self, sender, chat, data):
                self.sender_id, self.chat_id, self.data = sender, chat, data
                self.replies, self.answers = [], []
            async def answer(self, text, **kwargs):
                self.answers.append(text)
            async def respond(self, text, **kwargs):
                self.replies.append(text)

        async def scenario():
            bot = Bot()
            pending = asyncio.create_task(asyncio.sleep(60))
            agent.configure_control_bot(bot, {101, 202}, asyncio.Lock(), {pending})
            callback = bot.handlers[1]
            outsider = Event(303, 303, b'pause')
            await callback(outsider)
            self.assertFalse(agent.automation_state()[0])
            self.assertEqual(outsider.replies, [])
            group_event = Event(101, -400, b'pause')
            await callback(group_event)
            self.assertFalse(agent.automation_state()[0])
            stop = Event(101, 101, b'pause')
            await callback(stop)
            self.assertEqual(stop.replies, ['остановил'])
            self.assertTrue(agent.automation_state()[0])
            try:
                await pending
            except asyncio.CancelledError:
                pass
            self.assertTrue(pending.cancelled())
            resume = Event(202, 202, b'resume')
            await callback(resume)
            self.assertEqual(resume.replies, ['продолжил работу'])
            self.assertFalse(agent.automation_state()[0])
        asyncio.run(scenario())

    def test_cash_refusal_offers_operator_without_sending(self):
        reply = self.message(1, 'У меня нет наличных, можно переводом?', action='question',
                             question_topic='payment', needs_operator=True,
                             operator_reason='Нет наличных, просит перевод.')
        self.assertIn('Вызвать оператора?', reply)
        self.assertTrue(agent.pending_operator(101))
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_operator_yes_sends_problem_and_contact_once(self):
        issue = 'Нет наличных, просит перевод.'
        original = 'У меня нет наличных, можно переводом?'
        self.message(1, original, action='question', question_topic='payment',
                     needs_operator=True, operator_reason=issue)
        agent.init_db()
        reply = self.message(2, 'Да')
        self.assertIn('оператору', reply)
        self.message(2, 'Да')
        rows = self.rows('perfume_outbox')
        self.assertEqual(len(rows), 1)
        self.assertIn('Проблема клиента: ' + issue, rows[0][3])
        self.assertIn('Сообщение клиента: ' + original, rows[0][3])
        self.assertIn('@customer', rows[0][3])
        self.assertIn('tg://user?id=101', rows[0][3])
        self.assertEqual(rows[0][-1], 'operator')
        self.assertFalse(agent.pending_operator(101))

    def test_operator_no_does_not_notify(self):
        self.message(1, 'Не могу платить наличными')
        self.assertTrue(agent.pending_operator(101))
        reply = self.message(2, 'Нет, спасибо')
        self.assertIn('без оператора', reply)
        self.assertFalse(agent.pending_operator(101))
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_neutral_payment_question_does_not_escalate(self):
        reply = self.message(1, 'Картой можно?', action='question', question_topic='payment')
        self.assertNotIn('Вызвать оператора?', reply)
        self.assertFalse(agent.pending_operator(101))

    def test_operator_yes_is_not_order_confirmation(self):
        self.full_order()
        before = agent.draft_for(101)
        self.message(2, 'Наличных нет')
        self.message(3, 'Да, вызови оператора')
        self.assertEqual(agent.draft_for(101), before)
        with agent.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM perfume_outbox WHERE kind='order'").fetchone()[0], 0)
        reply = self.message(4, 'Заказ уже передан?', action='question', question_topic='order_status')
        self.assertIn('пока нет', reply)

    def test_operator_consent_is_isolated_by_customer(self):
        self.message(1, 'Наличных нет')
        self.message(1, 'Да', chat=202)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.assertTrue(agent.pending_operator(101))

    def test_other_edge_case_includes_customer_problem(self):
        self.message(1, 'Хочу забрать сам', action='question', question_topic='pickup',
                     needs_operator=True, operator_reason='Клиент просит самовывоз, нужен адрес точки.')
        self.message(2, 'Нужен оператор')
        self.assertIn('самовывоз', self.rows('perfume_outbox')[0][3])

    def handoff(self, start=1, chat=101):
        self.message(start, 'Наличных нет, хочу переводом', chat=chat,
                     action='question', question_topic='payment', needs_operator=True,
                     operator_reason='Нет наличных, хочет оплатить переводом.')
        self.message(start + 1, 'Да', chat=chat)

    def test_handoff_pauses_only_that_client_and_survives_restart(self):
        import time
        self.handoff()
        agent.init_db()
        self.assertFalse(agent.accepts_message(time.time() + 1, 101))
        self.assertTrue(agent.accepts_message(time.time() + 1, 202))
        agent.set_paused(True)
        agent.set_paused(False)
        self.assertTrue(agent.client_state(101)[0])

    def test_client_card_has_russian_problem_id_and_pause_time(self):
        self.handoff()
        row = self.rows('client_pauses')[0]
        card = agent.client_card(row)
        self.assertIn('Telegram ID клиента: 101', card)
        self.assertIn('Проблема: Нет наличных, хочет оплатить переводом.', card)
        self.assertIn('Приостановлен:', card)
        self.assertIn('(GMT+5)', card)
        self.assertIn('@customer', card)

    def test_resume_ignores_messages_sent_during_handoff(self):
        import time
        self.handoff()
        pause_id = self.rows('client_pauses')[0][0]
        old_message_time = time.time() - 5
        self.assertTrue(agent.resume_client(pause_id))
        self.assertFalse(agent.accepts_message(old_message_time, 101))
        self.assertTrue(agent.accepts_message(time.time() + 1, 101))

    def test_handoff_sends_operator_notice_but_holds_orders(self):
        self.full_order()
        self.message(2, 'Подтверждаю')
        self.handoff(start=3)
        requests = []
        async def send(request):
            requests.append(request)
        asyncio.run(agent.deliver_one(send, 'seller'))
        self.assertIn('Нужен оператор', requests[0].message)
        self.assertFalse(asyncio.run(agent.deliver_one(send, 'seller')))
        agent.resume_client(self.rows('client_pauses')[0][0])
        asyncio.run(agent.deliver_one(send, 'seller'))
        self.assertIn('Клиент : @customer', requests[1].message)

    def test_bot_card_is_queued_and_not_sent_twice(self):
        self.handoff()
        requests = []
        async def send(token, seller_id, row):
            requests.append((seller_id, row[1], agent.client_card(row)))
        asyncio.run(agent.deliver_control_notice('test-token', 202, send))
        asyncio.run(agent.deliver_control_notice('test-token', 202, send))
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0][:2], (202, 101))
        self.assertIn('Проблема:', requests[0][2])

    def test_authorized_admins_can_resume_and_stale_button_is_safe(self):
        self.handoff()
        first_id = self.rows('client_pauses')[0][0]

        class Bot:
            def __init__(self):
                self.handlers = []
            def on(self, spec):
                def register(handler):
                    self.handlers.append(handler)
                    return handler
                return register

        class Event:
            def __init__(self, sender, pause_id):
                self.sender_id = self.chat_id = sender
                self.data = f'resume_client:{pause_id}'.encode()
                self.answers, self.edits = [], []
            async def answer(self, text, **kwargs):
                self.answers.append(text)
            async def edit(self, text, **kwargs):
                self.edits.append(text)

        async def scenario():
            bot = Bot()
            agent.configure_control_bot(bot, {101, 202}, asyncio.Lock(), set(), seller_id=202)
            callback = bot.handlers[1]
            owner = Event(303, first_id)
            await callback(owner)
            self.assertTrue(agent.client_state(101)[0])
            self.assertEqual(owner.edits, [])
            seller = Event(202, first_id)
            await callback(seller)
            self.assertFalse(agent.client_state(101)[0])
            self.assertIn('Возобновлён:', seller.edits[0])
            self.handoff(start=3)
            second_id = self.rows('client_pauses')[-1][0]
            self.assertNotEqual(second_id, first_id)
            await callback(Event(202, first_id))
            self.assertTrue(agent.client_state(101)[0])
            await callback(Event(101, second_id))
            self.assertFalse(agent.client_state(101)[0])
        asyncio.run(scenario())

    def test_failed_admin_notification_does_not_block_other_admins(self):
        self.handoff()
        notified = []
        async def send(token, admin_id, row):
            if admin_id == 9001:
                raise agent.ControlNotificationError(403, 'user_must_start_bot')
            notified.append(admin_id)
        async def scenario():
            for _ in range(4):
                await agent.deliver_control_notice('test', 9002, send, {9001, 9002, 9003})
        asyncio.run(scenario())
        self.assertEqual(notified, [9002, 9003])
        with agent.connection() as db:
            statuses = db.execute('SELECT admin_id, sent FROM control_notice_delivery ORDER BY admin_id').fetchall()
        self.assertEqual(statuses, [(9001, 0), (9002, 1), (9003, 1)])

    def test_status_and_direct_resume_recover_missing_card_for_all_admins(self):
        self.handoff(chat=101)
        self.handoff(chat=202)
        class Bot:
            def __init__(self):
                self.handlers = []
            def on(self, spec):
                def register(handler):
                    self.handlers.append(handler)
                    return handler
                return register
        class Event:
            def __init__(self, sender, text):
                self.sender_id = self.chat_id = sender
                self.raw_text = text
                self.replies = []
            async def respond(self, text, **kwargs):
                self.replies.append(text)
        async def scenario():
            bot = Bot()
            agent.configure_control_bot(bot, {9001, 9002, 9003}, asyncio.Lock(), set(), seller_id=9002)
            command = bot.handlers[0]
            for admin in (9001, 9002, 9003):
                event = Event(admin, '/status')
                await command(event)
                self.assertTrue(any('Telegram ID клиента: 101' in text for text in event.replies))
                self.assertTrue(any('Telegram ID клиента: 202' in text for text in event.replies))
            outsider = Event(9004, '/resume_client 101')
            await command(outsider)
            self.assertTrue(agent.client_state(101)[0])
            manager = Event(9003, '/resume_client 101')
            await command(manager)
            self.assertFalse(agent.client_state(101)[0])
            self.assertTrue(agent.client_state(202)[0])
            self.assertIn('продолжил работу с клиентом 101', manager.replies[0])
        asyncio.run(scenario())

    def test_customer_summary_does_not_disclose_order_group(self):
        from unittest.mock import patch
        with patch.object(agent, 'ORDER_DESTINATION', '-5001096471'):
            summary = self.full_order()
        self.assertIn('передам данные оператору', summary)
        self.assertNotIn('Бешпармак', summary)
        self.assertNotIn('группу', summary)

    def test_order_group_and_operator_routing_are_separate(self):
        self.full_order()
        self.message(2, 'Подтверждаю')
        self.handoff(start=3, chat=202)
        requests = []
        async def transport(request):
            requests.append(request)
        asyncio.run(agent.deliver_one(transport, 'order-group', 'operator-account'))
        asyncio.run(agent.deliver_one(transport, 'order-group', 'operator-account'))
        self.assertEqual(requests[0].peer, 'order-group')
        self.assertEqual(requests[1].peer, 'order-group')
        self.assertEqual(requests[2].peer, 'operator-account')
        self.assertEqual(requests[1].message, requests[2].message)

    def test_old_queued_order_omits_delivery_fee_notice_when_forwarded(self):
        self.full_order()
        self.message(2, 'Подтверждаю')
        with agent.connection() as db, db:
            row = db.execute('SELECT id, payload FROM perfume_outbox').fetchone()
            db.execute('UPDATE perfume_outbox SET payload=? WHERE id=?',
                       (agent.DELIVERY_FEE_NOTE + '\n' + row[1], row[0]))
        requests = []
        async def transport(request):
            requests.append(request)
        asyncio.run(agent.deliver_one(transport, 'order-group'))
        self.assertNotIn(agent.DELIVERY_FEE_NOTE, requests[0].message)
        self.assertIn('Доставка : Дневная (16:00)', requests[0].message)

    def test_retry_keeps_telegram_deduplication_id(self):
        self.full_order()
        self.message(2, 'Подтверждаю')
        sent_requests = []

        async def transport(request):
            sent_requests.append(request)
            if len(sent_requests) == 1:
                raise ConnectionError('synthetic failure')

        asyncio.run(agent.deliver_one(transport, 'fixed-recipient'))
        with agent.connection() as db, db:
            row = db.execute('SELECT sent, attempts FROM perfume_outbox').fetchone()
            self.assertEqual(row, (0, 1))
            db.execute('UPDATE perfume_outbox SET next_attempt=0')
        asyncio.run(agent.deliver_one(transport, 'fixed-recipient'))
        self.assertEqual(sent_requests[0].random_id, sent_requests[1].random_id)
        self.assertEqual(sent_requests[1].peer, 'fixed-recipient')
        asyncio.run(agent.deliver_one(transport, 'fixed-recipient'))
        self.assertEqual(len(sent_requests), 2)
        with agent.connection() as db:
            self.assertEqual(db.execute('SELECT sent FROM perfume_outbox').fetchone()[0], 1)

    def test_parse_catalog_prices_from_telegram_post(self):
        prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        self.assertEqual(len(prices), 10)
        self.assertEqual(prices['ELFBAR 23000'], '14000')
        self.assertEqual(prices['Waka 10 Pro(с экраном)'], '13000')
        self.assertEqual(prices['Waka 20000'], '15000')
        self.assertEqual(prices['💨SKALA 50мг'], '5000')

    def test_refresh_prices_uses_telethon_post_and_stays_current(self):
        class Tg:
            def __init__(self, text):
                self.text = text
                self.calls = []

            async def get_messages(self, peer, ids=None):
                self.calls.append((peer, ids))
                return SimpleNamespace(message=self.text)

        tg = Tg(CATALOG_POST_TEXT)
        prices = asyncio.run(agent.refresh_prices(tg, force=True))
        self.assertEqual(tg.calls, [(agent.CATALOG_PEER, agent.CATALOG_POST)])
        self.assertEqual(prices['Waka 20000'], '15000')
        asyncio.run(agent.refresh_prices(tg))
        self.assertEqual(len(tg.calls), 1)
        agent._catalog_prices_at = 0
        tg.text = CATALOG_POST_TEXT.replace('Цена 15000 Tг', 'Цена 16000 Tг')
        prices = asyncio.run(agent.refresh_prices(tg))
        self.assertEqual(prices['Waka 20000'], '16000')
        self.assertEqual(len(tg.calls), 2)

    def test_refresh_prices_failure_keeps_last_known_prices(self):
        agent._catalog_prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        agent._catalog_prices_at = 0

        class BrokenTg:
            async def get_messages(self, peer, ids=None):
                raise ConnectionError('synthetic Telegram failure')

        prices = asyncio.run(agent.refresh_prices(BrokenTg(), force=True))
        self.assertEqual(prices['Waka 20000'], '15000')

    def test_price_matching_handles_shorthand_and_transliteration(self):
        prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        self.assertEqual(agent.price_for('вака 20к', prices), '15000')
        self.assertEqual(agent.price_for('вака 10к', prices), '13000')
        self.assertEqual(agent.price_for('ELFBAR 23000', prices), '14000')
        self.assertEqual(agent.price_for('Waka 8000 slim', prices), '11000')
        self.assertEqual(agent.price_for('skala 50 мг', prices), '5000')
        self.assertIsNone(agent.price_for('неизвестная модель', prices))

    def test_confirmed_order_uses_exact_group_format_and_catalog_price(self):
        prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        self.message(1, 'Заказ', prices=prices, action='order',
                     address='сыганак 13', phone='87754484800',
                     model='вака 20к', flavor='манго', delivery_slot='вечерняя')
        self.message(2, 'Подтверждаю', prices=prices)
        payload = self.rows('perfume_outbox')[0][3]
        self.assertEqual(payload, '\n'.join([
            'Клиент : @customer',
            'Адрес : сыганак 13',
            'Номер : 87754484800',
            'Модель : вака 20к',
            'Вкус : манго',
            'Доставка : Вечерняя (21:00)',
            '',
            '16000',
        ]))

    def test_new_model_is_matched_on_the_same_message(self):
        prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        extraction = agent.Extraction(action='order', model='вака двадцатка')
        resolved, _, rejected = asyncio.run(agent.resolve_order_model(
            self.fake_ai({'model': 'Waka 20000'}), 'хочу вака двадцатка', 101, extraction, prices))
        self.assertEqual((resolved.model, rejected), ('Waka 20000', None))

    def test_unmatched_model_asks_to_clarify_and_keeps_other_details(self):
        prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        extraction = agent.Extraction(action='order', model='вака 15к', flavor='манго',
                                      address='сыганак 13')
        resolved, _, rejected = asyncio.run(agent.resolve_order_model(
            self.fake_ai({'model': None}), 'вака 15к манго', 101, extraction, prices))
        reply = agent.process_message(101, 1, 'вака 15к манго', 'customer', resolved, prices, rejected)
        self.assertIn('Не нашёл модель «вака 15к»', reply)
        self.assertEqual(agent.draft_for(101), {'flavor': 'манго', 'address': 'сыганак 13'})

    def test_glm_outage_does_not_reject_model(self):
        class BrokenAI:
            def __init__(self):
                pass

            async def generate(self, **kwargs):
                raise ConnectionError('synthetic GLM failure')

        prices = agent.parse_catalog_prices(CATALOG_POST_TEXT)
        extraction = agent.Extraction(action='order', model='вака 15к')
        resolved, _, rejected = asyncio.run(agent.resolve_order_model(
            BrokenAI(), 'вака 15к', 101, extraction, prices))
        self.assertEqual((resolved.model, rejected), ('вака 15к', None))

    def test_openrouter_retry_and_history(self):
        calls = []

        def respond(request):
            self.assertEqual(request.headers['authorization'], 'Bearer test-only')
            body = json.loads(request.content)
            calls.append(body)
            if len(calls) == 1:
                return httpx.Response(503)
            return httpx.Response(200, json={'choices': [{'message': {
                'content': json.dumps({'action': 'other', 'answer': 'И вам спасибо!'})}}]})

        async def run():
            ai = agent.OpenRouter('test-only', transport=httpx.MockTransport(respond))
            try:
                return await agent.extract_message(ai, 'Спасибо', {}, history=agent.recent_turns(101))
            finally:
                await ai.client.aclose()

        self.message(1, 'Вака', action='order', model='Вака')
        self.message(2, 'Другое', chat=102)
        with agent.connection() as db, db:
            db.execute('UPDATE parsed_logs SET replied=1')
        delays, agent.OPENROUTER_RETRY_DELAYS = agent.OPENROUTER_RETRY_DELAYS, (0,)
        try:
            parsed = asyncio.run(run())
        finally:
            agent.OPENROUTER_RETRY_DELAYS = delays
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]['model'], agent.OPENROUTER_MODEL)
        history = json.loads(calls[0]['messages'][1]['content'])['recent_turns']
        self.assertEqual([turn['customer'] for turn in history], ['Вака'])
        reply = agent.process_message(101, 3, 'Спасибо', None, parsed)
        self.assertEqual(reply, 'И вам спасибо!')
        self.assertEqual(agent.draft_for(101), {'model': 'Вака'})

    def test_natural_follow_up_with_product_number_or_period(self):
        for prompt in ('Waka 20000 с манго. Куда доставить?', 'Пришлите адрес, пожалуйста.'):
            parsed = agent.Extraction(ask_for=['address'], follow_up=prompt)
            self.assertEqual(agent.request_details([agent.FIELD_LABELS['address']], parsed), prompt)

    def test_contextual_match_needs_no_second_call(self):
        parsed = agent.Extraction(action='order', model='вака двадцатка', matched_model='Waka 20000')
        ai = self.fake_ai({})
        result, _, _ = asyncio.run(agent.resolve_order_model(
            ai, 'вака двадцатка', 101, parsed, {'Waka 20000': '15000'}))
        self.assertEqual(result.model, 'Waka 20000')
        self.assertEqual(ai.calls, [])

    def test_exact_name_beats_longer_variant(self):
        prices = {'Waka 10000': '100', 'Waka 10000 Pro': '200'}
        self.assertEqual(agent.price_for('Waka 10000', prices), '100')

    def test_unlisted_model_omits_price(self):
        self.message(1, 'Заказ', prices={}, action='order',
                     address='сыганак 13', phone='87754484800',
                     model='неизвестка', flavor='манго', delivery_slot='Дневная (16:00)')
        self.message(2, 'Подтверждаю', prices={})
        payload = self.rows('perfume_outbox')[0][3]
        self.assertIn('Модель : неизвестка', payload)
        self.assertNotIn('\n\n', payload)

    def test_delivery_slot_is_required_and_normalized(self):
        reply = self.message(1, 'Заказ', action='order',
                             address='сыганак 13', phone='87754484800',
                             model='вака 20к', flavor='манго')
        self.assertIn(agent.DELIVERY_CHOICE, reply)
        self.message(2, 'Подтверждаю')
        self.assertEqual(self.rows('perfume_outbox'), [])
        summary = self.message(3, 'Вечерняя', prices=agent.parse_catalog_prices(CATALOG_POST_TEXT),
                               action='order', delivery_slot='вечерний выезд в 21:00')
        self.assertIn('Доставка: Вечерняя (21:00)', summary)
        self.assertIn('Итого: 16000', summary)
        self.assertEqual(agent.draft_for(101)['delivery_slot'], 'Вечерняя (21:00)')
        self.message(4, 'Подтверждаю', prices=agent.parse_catalog_prices(CATALOG_POST_TEXT))
        self.assertIn('Доставка : Вечерняя (21:00)', self.rows('perfume_outbox')[0][3])
        self.assertTrue(self.rows('perfume_outbox')[0][3].endswith('\n\n16000'))

    def test_delivery_preference_detection(self):
        for text in ('Можно доставить ровно в 18:00?', 'Доставка к 18:00',
                     'Привезите побыстрее', 'Срочно нужна доставка',
                     'Доставьте до 16:00', 'Можно после 21:00?'):
            self.assertTrue(agent.delivery_preference(text), text)
        for text in ('Во сколько доставка?', 'Дневная выезжает в 16:00?',
                     'Адрес сыганак 13', 'Какой вкус?'):
            self.assertFalse(agent.delivery_preference(text), text)

    def test_delivery_requests_go_to_courier_and_keep_order_open(self):
        self.message(1, 'Waka', action='order', model='Waka 20000')
        for number, text in enumerate(('Можно доставить ровно в 18:00?', 'Привезите побыстрее',
                                        'Через скок приедет?', 'До какого времени доставите?',
                                        'Можно адрес поменять?'), 2):
            reply = self.message(number, text, action='question', needs_operator=True)
            self.assertIn(agent.COURIER_CONTACT, reply)
            self.assertNotIn('Вызвать оператора?', reply)
            self.assertFalse(agent.pending_operator(101))
            self.assertFalse(agent.client_state(101)[0])
            self.assertEqual(agent.draft_for(101)['model'], 'Waka 20000')
        self.assertEqual(self.rows('perfume_outbox'), [])

    def test_greeting_and_questions_include_operator_note(self):
        greeting = self.message(1, 'Привет')
        self.assertIn(agent.OPERATOR_NOTE, greeting)
        answer = self.message(2, 'Когда доставка?', action='question', question_topic='delivery')
        self.assertIn(agent.COURIER_CONTACT, answer)
        self.assertFalse(agent.pending_operator(101))

    def test_customer_can_call_operator_directly_at_any_point(self):
        reply = self.message(1, 'Вызвать оператора')
        self.assertIn('Передам ваш вопрос оператору', reply)
        self.assertFalse(agent.pending_operator(101))
        rows = self.rows('perfume_outbox')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][-1], 'operator')
        self.assertIn('Клиент вызвал оператора.', rows[0][3])
        self.assertIn('@customer', rows[0][3])
        self.assertIn('tg://user?id=101', rows[0][3])
        self.assertTrue(agent.client_state(101)[0])

    def test_direct_operator_call_preserves_draft_and_blocks_confirmation(self):
        self.full_order()
        reply = self.message(2, '«Вызвать оператора»')
        self.assertIn('Передам ваш вопрос оператору', reply)
        self.assertTrue(agent.draft_for(101))
        self.assertEqual(len(self.rows('perfume_outbox')), 1)
        self.message(3, 'Да')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)
        self.assertEqual(self.rows('perfume_outbox')[0][-1], 'operator')

    def test_mixed_order_details_and_delivery_preference_keeps_draft(self):
        self.message(1, 'Адрес сыганак 13, +77000000000, вака 20к, манго, доставьте к 18:00',
                     action='order', address='сыганак 13', phone='+77000000000',
                     model='вака 20к', flavor='манго')
        self.assertEqual(agent.draft_for(101), {'address': 'сыганак 13', 'phone': '+77000000000',
                                                'model': 'вака 20к', 'flavor': 'манго'})
        self.assertFalse(agent.pending_operator(101))


if __name__ == '__main__':
    unittest.main()
