import asyncio
from datetime import datetime, timedelta
import json
import unittest
import agent
import test_amendments


class ScopeExpiryTests(unittest.TestCase):
    setUp = test_amendments.AmendmentTests.setUp
    tearDown = test_amendments.AmendmentTests.tearDown
    message = test_amendments.AmendmentTests.message
    rows = test_amendments.AmendmentTests.rows
    full_order = test_amendments.AmendmentTests.full_order
    confirmed = test_amendments.AmendmentTests.confirmed
    prices = test_amendments.AmendmentTests.prices

    def test_off_topic_refusal_preserves_draft_and_ignores_ai_answer(self):
        self.full_order(prices=self.prices)
        before = agent.draft_for(101)
        reply = self.message(2, 'Напиши калькулятор на питоне', out_of_scope=True,
            action='other', answer='print(2+2)', model='fictional', needs_operator=True)
        self.assertIn('только для оформления заказов', reply)
        self.assertNotIn('print', reply)
        self.assertEqual(agent.draft_for(101), before)
        self.assertEqual(self.rows('perfume_outbox'), [])
        self.assertEqual(self.rows('operator_offers'), [])

    def test_off_topic_refusal_preserves_pending_amendment(self):
        self.confirmed()
        self.message(4, 'Поменяй адрес', address='Другой 1', order_intent='amend')
        before = self.rows('order_edit_drafts')
        self.message(5, 'Сыграем в игру', out_of_scope=True)
        self.assertEqual(self.rows('order_edit_drafts'), before)

    def test_order_expires_at_30_hours_from_confirmation(self):
        self.confirmed()
        initial = self.clock_mock.return_value
        self.clock_mock.return_value = initial + timedelta(hours=29, minutes=59)
        self.assertEqual(len(agent.remembered_orders(101)['orders']), 1)
        self.clock_mock.return_value = initial + timedelta(hours=30)
        self.assertEqual(agent.remembered_orders(101)['orders'], [])
        self.assertEqual(self.rows('confirmed_orders'), [])
        self.assertNotIn('манго', self.message(4, 'Что я заказал?', order_intent='view'))
        self.assertNotIn('15000', self.message(5, 'Сколько всего?', action='question', question_topic='order_total'))
        self.assertIn('пока нет', self.message(6, 'Статус заявки?', action='question', question_topic='order_status'))
        agent.init_db()
        self.assertEqual(agent.remembered_orders(101)['orders'], [])

    def test_amendment_does_not_extend_lifetime(self):
        self.confirmed()
        initial = self.clock_mock.return_value
        self.message(4, 'Поменяй адрес', address='Другой 1', order_intent='amend')
        self.message(5, 'да')
        self.clock_mock.return_value = initial + timedelta(hours=30)
        agent.remembered_orders(101)
        self.assertEqual(self.rows('confirmed_orders'), [])

    def test_order_number_never_reused_after_expiry(self):
        self.confirmed()
        old_id = self.rows('confirmed_orders')[0][0]
        self.clock_mock.return_value += timedelta(hours=30)
        agent.remembered_orders(101)
        agent.init_db()
        self.clock_mock.return_value = datetime(2027, 1, 3, 15, 0, tzinfo=agent.SHOP_TIMEZONE)
        self.full_order(number=4, prices=self.prices)
        self.message(5, 'да', prices=self.prices)
        self.assertGreater(self.rows('confirmed_orders')[0][0], old_id)

    def test_expiry_clears_pending_and_old_ai_context(self):
        self.confirmed()
        self.message(4, 'Поменяй адрес', address='Другой 1', order_intent='amend')
        with agent.connection() as db, db:
            db.execute('UPDATE parsed_logs SET replied=1')
        self.clock_mock.return_value += timedelta(hours=30)
        self.assertEqual(agent.recent_turns(101), [])
        self.assertEqual(self.rows('order_edit_drafts'), [])

    def test_pending_group_update_still_sends_after_memory_expiry(self):
        self.confirmed()
        self.message(4, 'Поменяй адрес', address='Другой 1', order_intent='amend')
        self.message(5, 'да')
        self.clock_mock.return_value += timedelta(hours=30)
        sent = []
        async def transport(request):
            sent.append(request.message)
        self.assertTrue(asyncio.run(agent.deliver_one(transport, 'group')))
        self.assertEqual(self.rows('confirmed_orders'), [])
        self.assertIn('Другой 1', sent[0])

    def test_existing_update_job_migrates_before_expiry(self):
        self.confirmed()
        self.message(4, 'Поменяй адрес', address='Другой 1', order_intent='amend')
        self.message(5, 'да')
        with agent.connection() as db, db:
            db.execute('UPDATE order_update_jobs SET parent_outbox_id=NULL')
        self.clock_mock.return_value += timedelta(hours=30)
        agent.init_db()
        self.assertEqual(self.rows('confirmed_orders'), [])
        self.assertEqual(self.rows('order_update_jobs')[0][2], self.rows('perfume_outbox')[0][0])

    def test_operator_card_converts_to_gmt_plus_five(self):
        stamp = datetime(2027, 1, 2, 10, 0, tzinfo=agent.timezone.utc).timestamp()
        row = (1, 101, 'customer', 'test', 'test', stamp, 1, 0)
        card = agent.client_card(row)
        self.assertIn('02.01.2027 15:00:00 (GMT+5)', card)
        self.assertNotIn('UTC', card)

    def test_order_selection_uses_gmt_plus_five(self):
        self.confirmed()
        self.full_order(number=4, prices=self.prices)
        self.message(5, 'да', prices=self.prices)
        reply = self.message(6, 'Поменяй адрес', order_intent='amend')
        self.assertIn('15:00 (GMT+5)', reply)
        self.assertNotIn('UTC', reply)


if __name__ == '__main__':
    unittest.main()
