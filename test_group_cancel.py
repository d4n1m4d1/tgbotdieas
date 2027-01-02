import asyncio
from datetime import timedelta
from types import SimpleNamespace
import unittest
from telethon.tl.types import UpdateMessageID
import agent
import test_amendments


class GroupTransport:
    def __init__(self, auto_ack=True):
        self.auto_ack = auto_ack
        self.history = []
        self.requests = []
        self.actions = []
        self.fail_replacement = False
        self.fail_delete = False
        self.next_id = 1000

    def add(self, text, sender=77, reply=None, outgoing=False):
        self.next_id += 1
        message = SimpleNamespace(id=self.next_id, raw_text=text, sender_id=sender,
                                  reply_to_msg_id=reply, out=outgoing)
        self.history.insert(0, message)
        return message

    async def __call__(self, request):
        self.requests.append(request)
        if self.fail_replacement and request.message != '/отмена' and len(self.requests) > 1:
            self.fail_replacement = False
            raise ConnectionError('synthetic replacement failure')
        self.actions.append(('send', request.message))
        reply = request.reply_to.reply_to_msg_id if request.reply_to else None
        message = self.add(request.message, sender=1, reply=reply, outgoing=True)
        if request.message == '/отмена' and self.auto_ack:
            self.add('✅ Заказ убран из выручки', reply=message.id)
        return SimpleNamespace(updates=[UpdateMessageID(id=message.id, random_id=request.random_id)])

    async def get_entity(self, username):
        assert username == 'templemoney_bot'
        return SimpleNamespace(id=77, username='templemoney_bot', bot=True)

    async def iter_messages(self, recipient, limit):
        for message in self.history[:limit]:
            yield message

    async def delete_messages(self, recipient, ids, revoke):
        if self.fail_delete:
            self.fail_delete = False
            raise ConnectionError('synthetic delete failure')
        self.actions.append(('delete', list(ids)))
        self.history = [m for m in self.history if m.id not in ids]


class GroupCancellationTests(unittest.TestCase):
    setUp = test_amendments.AmendmentTests.setUp
    tearDown = test_amendments.AmendmentTests.tearDown
    message = test_amendments.AmendmentTests.message
    rows = test_amendments.AmendmentTests.rows
    full_order = test_amendments.AmendmentTests.full_order
    confirmed = test_amendments.AmendmentTests.confirmed
    prices = test_amendments.AmendmentTests.prices

    def start(self, auto_ack=True):
        self.transport = GroupTransport(auto_ack)
        self.confirmed(sent=False)
        self.deliver()
        self.original = self.rows('group_message_receipts')[0][1]

    def deliver(self):
        with agent.connection() as db, db:
            db.execute('UPDATE perfume_outbox SET next_attempt=0')
        return asyncio.run(agent.deliver_one(self.transport, 'group'))

    def change_model(self, message_id=4, model='Waka solo 2500'):
        self.message(message_id, 'Поменяй модель', order_intent='amend', model=model, prices=self.prices)
        self.message(message_id+1, 'да')

    def test_cancels_by_reply_waits_for_bot_deletes_then_sends_full_order(self):
        self.start()
        self.change_model()
        self.deliver()
        cancel = self.transport.requests[1]
        self.assertEqual(cancel.message, '/отмена')
        self.assertEqual(cancel.reply_to.reply_to_msg_id, self.original)
        self.assertEqual(self.transport.actions[3], ('delete', [self.original]))
        self.assertEqual(self.transport.actions[2][0], 'send')
        replacement = self.transport.requests[-1].message
        self.assertIn('Адрес : Тестовая улица, 1', replacement)
        self.assertIn('Номер : +7 700 000 00 00', replacement)
        self.assertIn('Модель : Waka solo 2500', replacement)
        self.assertIn('Вкус : манго', replacement)
        self.assertTrue(replacement.endswith('\n\n6000'))
        self.assertEqual(self.rows('order_replacements')[0][6], 1)

    def test_waits_and_rejects_spoof_unrelated_and_old_acknowledgements(self):
        self.start(auto_ack=False)
        self.change_model()
        self.deliver()
        cancel_id = self.rows('order_replacements')[0][4]
        self.transport.add('Заказ убран из выручки', sender=88, reply=cancel_id)
        self.transport.add('Заказ убран из выручки', sender=77, reply=999)
        self.transport.add('/отмена', sender=88, reply=999)
        self.transport.add('Заказ убран из выручки', sender=77)
        self.deliver()
        self.assertEqual(len(self.transport.requests), 2)
        self.assertFalse(any(a[0] == 'delete' for a in self.transport.actions))
        self.transport.add('Заказ убран из выручки', sender=77, reply=cancel_id)
        self.deliver()
        self.assertEqual(len(self.transport.requests), 3)
        self.assertEqual(sum(a[0] == 'delete' for a in self.transport.actions), 1)

    def test_retry_after_deletion_does_not_repeat_cancel_or_delete(self):
        self.start()
        self.change_model()
        self.transport.fail_replacement = True
        self.deliver()
        agent.init_db()
        self.deliver()
        self.assertEqual(sum(r.message == '/отмена' for r in self.transport.requests), 1)
        self.assertEqual(sum(a[0] == 'delete' for a in self.transport.actions), 1)
        self.assertEqual(self.transport.requests[-1].random_id, self.transport.requests[-2].random_id)
        self.assertEqual(self.rows('perfume_outbox')[-1][5], 1)

    def test_unthreaded_real_bot_acknowledgement_unblocks_replacement(self):
        self.start(auto_ack=False)
        self.change_model()
        self.deliver()
        self.transport.add('Заказ убран из выручки')
        self.deliver()
        self.assertTrue(self.transport.requests[-1].message.endswith('\n\n6000'))
        self.assertTrue(any(a == ('delete', [self.original]) for a in self.transport.actions))
        new_id = self.rows('group_message_receipts')[-1][1]
        self.assertIn(new_id, [m.id for m in self.transport.history])

    def test_already_removed_after_manual_cancellation_is_recoverable(self):
        self.start(auto_ack=False)
        self.transport.add('/отмена', sender=88, reply=self.original)
        self.transport.add('Заказ убран из выручки')
        self.change_model()
        self.deliver()
        self.assertEqual(len(self.transport.requests), 2)
        self.transport.add('Это сообщение и так не учтено')
        self.deliver()
        self.assertTrue(self.transport.requests[-1].message.endswith('\n\n6000'))

    def test_delete_retry_never_resends_or_removes_new_order(self):
        self.start()
        self.change_model()
        self.transport.fail_delete = True
        self.deliver()
        self.assertEqual(self.rows('perfume_outbox')[-1][5], 0)
        new_id = self.rows('group_message_receipts')[-1][1]
        agent.init_db()
        count = len(self.transport.requests)
        self.deliver()
        self.assertEqual(len(self.transport.requests), count)
        self.assertEqual(self.transport.actions[-1], ('delete', [self.original]))
        self.assertIn(new_id, [m.id for m in self.transport.history])
        self.assertEqual(self.rows('perfume_outbox')[-1][5], 1)

    def test_deletion_target_is_pinned_before_cancel(self):
        self.start(auto_ack=False)
        self.change_model()
        self.deliver()
        self.assertEqual(self.rows('order_replacements')[0][7], self.original)
        with agent.connection() as db, db:
            db.execute('UPDATE group_message_receipts SET message_id=99999 WHERE outbox_id=1')
        self.transport.add('Заказ убран из выручки')
        self.deliver()
        self.assertEqual(self.transport.actions[-1], ('delete', [self.original]))

    def test_send_failure_keeps_old_message_until_replacement_succeeds(self):
        self.start()
        self.change_model()
        self.transport.fail_replacement = True
        self.deliver()
        self.assertFalse(any(a[0] == 'delete' for a in self.transport.actions))
        self.assertIn(self.original, [m.id for m in self.transport.history])
        self.deliver()
        self.assertEqual(self.transport.actions[-1], ('delete', [self.original]))

    def test_second_price_change_cancels_latest_replacement(self):
        self.start()
        self.change_model()
        self.deliver()
        latest_message = self.rows('group_message_receipts')[-1][1]
        self.change_model(message_id=6, model='ELFBAR 23000')
        self.deliver()
        cancels = [r for r in self.transport.requests if r.message == '/отмена']
        self.assertEqual([r.reply_to.reply_to_msg_id for r in cancels], [self.original, latest_message])

    def test_contact_and_flavor_changes_do_not_cancel(self):
        self.start()
        self.message(4, 'Поменяй адрес и вкус', address='Другой 1', flavor='кола',
                     order_intent='amend', prices=self.prices)
        self.message(5, 'да')
        self.deliver()
        self.assertEqual(self.rows('order_replacements'), [])
        self.assertFalse(any(r.message == '/отмена' for r in self.transport.requests))
        self.assertIn('Другой 1', self.transport.requests[-1].message)

    def test_unsent_original_is_updated_without_cancel(self):
        self.transport = GroupTransport()
        self.confirmed(sent=False)
        self.change_model()
        self.deliver()
        self.assertEqual(len(self.transport.requests), 1)
        self.assertTrue(self.transport.requests[0].message.endswith('\n\n6000'))

    def test_legacy_receipt_recovered_only_with_unique_outgoing_match(self):
        self.start()
        with agent.connection() as db, db:
            db.execute('DELETE FROM group_message_receipts')
        self.change_model()
        self.deliver()
        self.assertEqual(self.transport.requests[1].reply_to.reply_to_msg_id, self.original)

    def test_ambiguous_legacy_message_never_cancelled(self):
        self.start()
        self.transport.add(self.transport.requests[0].message, sender=1, outgoing=True)
        with agent.connection() as db, db:
            db.execute('DELETE FROM group_message_receipts')
        self.change_model()
        self.deliver()
        self.assertEqual(len(self.transport.requests), 1)
        self.assertEqual(self.rows('perfume_outbox')[-1][5], 0)

    def test_waiting_update_survives_order_memory_expiry(self):
        self.start(auto_ack=False)
        self.change_model()
        self.deliver()
        cancel_id = self.rows('order_replacements')[0][4]
        self.clock_mock.return_value += timedelta(hours=24)
        agent.remembered_orders(101)
        self.transport.add('Заказ убран из выручки', reply=cancel_id)
        self.deliver()
        self.assertTrue(self.transport.requests[-1].message.endswith('\n\n6000'))

    def test_quantity_change_also_cancels_when_total_changes(self):
        self.start()
        self.message(4, 'Поменяй на две штуки', order_intent='amend', prices=self.prices,
                     items=[dict(model='ELFBAR 23000', flavor='манго', quantity=2)])
        self.message(5, 'да')
        self.deliver()
        self.assertEqual(self.transport.requests[1].message, '/отмена')
        self.assertTrue(self.transport.requests[-1].message.endswith('\n\n29000'))


class EditSelectionTests(unittest.TestCase):
    setUp = test_amendments.AmendmentTests.setUp
    tearDown = test_amendments.AmendmentTests.tearDown
    message = test_amendments.AmendmentTests.message
    rows = test_amendments.AmendmentTests.rows
    full_order = test_amendments.AmendmentTests.full_order
    prices = test_amendments.AmendmentTests.prices

    def test_latest_then_address_then_actual_address_across_restart(self):
        self.full_order(prices=self.prices)
        self.message(2, 'да', prices=self.prices)
        self.full_order(number=3, prices=self.prices)
        self.message(4, 'да', prices=self.prices)
        reply = self.message(5, 'А адрес поменять можно?', order_intent='amend', edit_field='address')
        self.assertIn('Какой заказ', reply)
        reply = self.message(6, 'Последний', order_intent='amend', order_id=2)
        self.assertIn('новый адрес', reply)
        agent.init_db()
        reply = self.message(7, 'Адрес', order_intent='amend', edit_field='address')
        self.assertIn('новый адрес', reply)
        reply = self.message(8, 'Сыганак 13 кв 2', action='order', address='Сыганак 13 кв 2')
        self.assertIn('Подтверждаете', reply)
        self.message(9, 'да')
        self.assertEqual(agent.remembered_orders(101)['orders'][0]['details']['address'], 'Сыганак 13 кв 2')
        self.assertNotEqual(agent.remembered_orders(101)['orders'][1]['details']['address'], 'Сыганак 13 кв 2')
        self.assertEqual(self.rows('order_edit_sessions'), [])

    def test_cancel_while_selecting_order_and_new_order_clear_selection(self):
        self.full_order(prices=self.prices)
        self.message(2, 'да', prices=self.prices)
        self.message(3, 'Поменяй номер', order_intent='amend', edit_field='phone')
        self.assertIn('новый номер', self.message(4, 'Номер', order_intent='amend', edit_field='phone'))
        self.message(5, '/cancel')
        self.assertEqual(self.rows('order_edit_sessions'), [])
        self.message(6, 'Поменяй номер', order_intent='amend', edit_field='phone')
        self.message(7, 'Новый заказ', action='order', order_intent='new', model='Waka solo 2500')
        self.assertEqual(self.rows('order_edit_sessions'), [])


if __name__ == '__main__':
    unittest.main()
