import asyncio
from datetime import datetime
import json
import unittest

import agent
import test_agent


class AmendmentTests(unittest.TestCase):
    setUp = test_agent.WorkflowTests.setUp
    tearDown = test_agent.WorkflowTests.tearDown
    message = test_agent.WorkflowTests.message
    rows = test_agent.WorkflowTests.rows
    full_order = test_agent.WorkflowTests.full_order
    prices = {'ELFBAR 23000': 14000, 'Waka solo 2500': 5000}

    def confirmed(self, slot='Дневная (16:00)', sent=True):
        self.full_order(prices=self.prices)
        if slot.startswith('Вечерняя'):
            self.message(2, 'вечером', action='order', delivery_slot=slot, prices=self.prices)
        self.message(3, 'Подтверждаю', prices=self.prices)
        if sent:
            with agent.connection() as db, db:
                db.execute("UPDATE perfume_outbox SET sent=1")

    def now(self, hour, minute=0, day=2):
        self.clock_mock.return_value = datetime(2027, 1, day, hour, minute, tzinfo=agent.SHOP_TIMEZONE)

    def saved(self):
        return json.loads(self.rows('confirmed_orders')[0][3])

    def test_address_staged_and_persisted_with_amount_free_notice(self):
        self.confirmed()
        reply = self.message(4, 'Поменяй адрес', address='Сыганак 10', order_intent='amend')
        self.assertIn('Подтверждаете', reply)
        self.assertNotEqual(self.saved()['address'], 'Сыганак 10')
        agent.init_db()
        self.message(5, 'да')
        self.assertEqual(self.saved()['address'], 'Сыганак 10')
        notice = self.rows('perfume_outbox')[-1][3]
        self.assertIn('Сыганак 10', notice)
        self.assertNotIn('15000', notice)
        self.assertNotIn('сумм', notice)
        self.assertEqual(agent.draft_for(101), {})

    def test_flavor_and_phone_notice_without_sum(self):
        self.confirmed()
        self.message(4, 'Поменяй вкус и номер', order_intent='amend', flavor='кола',
                     phone='+77001234567', prices=self.prices)
        self.message(5, 'да')
        payload = self.rows('perfume_outbox')[-1][3]
        self.assertIn('кола', payload)
        self.assertIn('+77001234567', payload)
        self.assertNotIn('сумм', payload)

    def test_model_change_recalculates_amount(self):
        self.confirmed()
        self.message(4, 'Поменяй модель', order_intent='amend', model='Waka solo 2500', prices=self.prices)
        self.message(5, 'да')
        payload = self.rows('perfume_outbox')[-1][3]
        self.assertTrue(payload.endswith('\n\n6000'))
        self.assertNotIn('Новая сумма:', payload)
        self.assertNotIn(agent.DELIVERY_FEE_NOTE, payload)
        self.assertEqual(self.rows('confirmed_orders')[0][5], 6000)

    def test_day_cutoff_and_no_reopening_next_day(self):
        self.confirmed()
        for hour, day in [(16, 2), (10, 3)]:
            self.now(hour, day=day)
            reply = self.message(4 + day, 'Поменяй вкус', flavor='кола', order_intent='amend')
            self.assertIn('нельзя', reply)
            self.assertIn(agent.COURIER_CONTACT, reply)
            self.assertEqual(self.saved()['flavor'], 'манго')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)

    def test_evening_changes_allowed_until_21(self):
        self.confirmed('Вечерняя (21:00)')
        self.now(20, 59)
        self.message(4, 'Поменяй номер', phone='+77001234567', order_intent='amend')
        self.message(5, 'да')
        self.assertEqual(self.saved()['phone'], '+77001234567')
        self.now(21)
        reply = self.message(6, 'Поменяй адрес', address='Новый 1', order_intent='amend')
        self.assertIn(agent.COURIER_CONTACT, reply)
        self.assertNotEqual(self.saved()['address'], 'Новый 1')
        self.assertIn('нельзя', self.message(7, 'Поменяй вкус', flavor='кола', order_intent='amend'))
        self.assertIn(agent.COURIER_CONTACT, self.message(8, 'Поменяй номер', phone='+77001111111', order_intent='amend'))

    def test_operator_call_during_edit_still_works(self):
        self.confirmed()
        self.message(4, 'Поменяй адрес', address='Другой 2', order_intent='amend')
        self.message(5, 'Вызвать оператора')
        self.assertEqual(self.rows('perfume_outbox')[-1][-1], 'operator')
        self.assertTrue(self.rows('order_edit_drafts'))

    def test_flavor_change_preserves_confirmed_price(self):
        self.confirmed()
        self.message(4, 'Поменяй вкус', flavor='кола', order_intent='amend', prices={'ELFBAR 23000': 19000})
        self.message(5, 'да')
        self.assertEqual(self.rows('confirmed_orders')[0][5], 15000)

    def test_cutoff_rechecked_on_confirmation(self):
        self.confirmed()
        self.now(15, 59)
        self.message(4, 'Поменяй вкус', flavor='кола', order_intent='amend', prices=self.prices)
        self.now(16)
        self.assertIn('нельзя', self.message(5, 'да'))
        self.assertEqual(self.saved()['flavor'], 'манго')
        self.assertEqual(self.rows('order_edit_drafts'), [])

    def test_cancel_and_duplicate_confirmation(self):
        self.confirmed()
        self.message(4, 'Поменяй адрес', address='Другой 2', order_intent='amend')
        self.message(5, '/cancel')
        self.assertNotEqual(self.saved()['address'], 'Другой 2')
        self.message(6, 'Поменяй адрес', address='Другой 3', order_intent='amend')
        self.message(7, 'да')
        self.message(7, 'да')
        self.assertEqual(len(self.rows('perfume_outbox')), 2)

    def test_unsent_order_updated_without_duplicate(self):
        self.confirmed(sent=False)
        self.message(4, 'Поменяй адрес', address='Новый 9', order_intent='amend')
        self.message(5, 'да')
        self.assertEqual(len(self.rows('perfume_outbox')), 1)
        self.assertIn('Новый 9', self.rows('perfume_outbox')[0][3])

    def test_customer_cannot_target_another_order(self):
        self.confirmed()
        reply = self.message(4, 'Поменяй заказ 1', chat=202, order_intent='amend', order_id=1, address='чужой')
        self.assertIn('Не нашёл', reply)
        self.assertNotEqual(self.saved()['address'], 'чужой')

    def test_view_and_new_order_are_separate(self):
        self.confirmed()
        self.assertIn('манго', self.message(4, 'Что я заказал?', order_intent='view'))
        self.message(5, 'Новый заказ', order_intent='new', action='order', model='Waka solo 2500')
        self.assertNotIn('address', agent.draft_for(101))
        self.assertEqual(self.saved()['model'], 'ELFBAR 23000')

    def test_backfill_legacy_and_basket(self):
        self.confirmed()
        with agent.connection() as db, db:
            db.execute('DELETE FROM confirmed_orders')
        agent.init_db()
        self.assertEqual(self.saved()['model'], 'ELFBAR 23000')
        self.assertEqual(self.rows('confirmed_orders')[0][5], 15000)
        self.message(4, 'Поменяй адрес', order_intent='amend', address='Новый 8')
        self.message(5, 'да')
        agent.init_db()
        self.assertEqual(self.saved()['address'], 'Новый 8')

    def test_backfill_basket_preserves_quantities(self):
        self.full_order(prices=self.prices)
        self.message(2, 'две штуки', action='order', prices=self.prices,
                     items=[dict(model='ELFBAR 23000', flavor='манго', quantity=2),
                            dict(model='Waka solo 2500', flavor='кола', quantity=1)])
        self.message(3, 'да', prices=self.prices)
        with agent.connection() as db, db:
            db.execute('DELETE FROM confirmed_orders')
        agent.init_db()
        self.assertEqual([i['quantity'] for i in self.saved()['items']], [2, 1])
        self.assertEqual(self.rows('confirmed_orders')[0][5], 34000)

    def test_amendment_waits_for_original_and_prior_update(self):
        self.confirmed(sent=False)
        with agent.connection() as db, db:
            db.execute('UPDATE perfume_outbox SET attempts=1, next_attempt=?', (10**12,))
        self.message(4, 'Поменяй адрес', order_intent='amend', address='Новый 8')
        self.message(5, 'да')
        sent = []
        async def transport(request):
            sent.append(request.message)
        self.assertFalse(asyncio.run(agent.deliver_one(transport, 'group')))
        with agent.connection() as db, db:
            db.execute("UPDATE perfume_outbox SET sent=1 WHERE kind='order'")
        self.assertTrue(asyncio.run(agent.deliver_one(transport, 'group')))
        self.assertEqual(len(sent), 1)


if __name__ == '__main__':
    unittest.main()
