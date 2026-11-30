from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestBilling(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        A = env['account.account']
        types = {'asset_current': 'account.data_account_type_current_assets', 'liability_current': 'account.data_account_type_current_liabilities'}
        acc = lambda code, typ: A.create({'code': code, 'name': 'Test %s' % code, 'user_type_id': env.ref(types[typ]).id})  # noqa: E731
        env.company.write({'construction_retention_receivable_id': acc('TRR1', 'asset_current').id,
                           'construction_retention_payable_id': acc('TRP1', 'liability_current').id,
                           'construction_advance_account_id': acc('TAD1', 'asset_current').id,
                           'construction_wht_account_id': acc('TWH1', 'liability_current').id})
        cls.site = env['project.project'].create({'name': 'Tower H', 'is_construction': True, 'retention_percent': 10})
        cls.client = env['res.partner'].create({'name': 'Owner Ltd'})
        cls.sub = env['res.partner'].create({'name': 'Pipe Fitters'})

    def _ledger_actual(self):
        return sum(self.env['construction.cost.ledger'].search([('project_id', '=', self.site.id), ('entry_type', '=', 'actual')]).mapped('amount'))

    def test_subcontract_running_bills(self):
        sc = self.env['construction.subcontract'].create({
            'title': 'Plumbing', 'project_id': self.site.id, 'partner_id': self.sub.id, 'retention_percent': 10,
            'tax_withheld_percent': 5, 'advance_amount': 500, 'advance_recovery_percent': 20,
            'cost_code_id': self.env.ref('construction_project_control.cc_0702').id,
            'line_ids': [(0, 0, {'name': 'Pipe laying', 'quantity': 100, 'rate': 50})]})
        self.assertEqual(sc.amount, 5000)
        with self.assertRaises(UserError):
            sc.action_new_bill()
        sc.action_start()
        b1 = self.env['construction.ra.bill'].browse(sc.action_new_bill()['res_id'])
        self.assertTrue(b1.name.startswith('SRA/'))
        b1.line_ids.qty = 40
        self.assertEqual((b1.gross_amount, b1.retention_amount, b1.advance_amount, b1.tax_withheld_amount, b1.net_amount),
                         (2000, 200, 400, 100, 1300))
        b1.action_submit()
        b1.action_approve()
        move = b1.move_id
        self.assertEqual((move.move_type, move.amount_total), ('in_invoice', 1300))
        move.invoice_date = move.date
        move.action_post()
        self.assertEqual(self._ledger_actual(), 2000)  # gross work done is the site cost

        b2 = self.env['construction.ra.bill'].browse(sc.action_new_bill()['res_id'])
        b2.line_ids.qty = 70
        self.assertEqual((b2.line_ids.previous_qty, b2.line_ids.cumulative_qty), (40, 110))
        with self.assertRaises(UserError):
            b2.action_submit()  # over the contract quantity
        b2.line_ids.write({'qty': 0, 'nos': 2, 'length': 30})  # measured 2 x 30 m
        self.assertEqual((b2.line_ids.current_qty, b2.gross_amount, b2.advance_amount), (60, 3000, 100))  # only 100 advance left
        b2.is_final = True
        b2.action_submit()
        b2.action_approve()
        self.assertEqual((sc.state, sc.billed_amount, sc.retention_held, sc.advance_recovered), ('closed', 5000, 500, 500))
        rel = self.env['account.move'].browse(sc.action_release_retention()['res_id'])
        self.assertEqual(rel.amount_total, 500)
        with self.assertRaises(UserError):
            sc.action_release_retention()

    def test_client_bill_from_boq(self):
        boq = self.env['construction.boq'].create({'title': 'Main', 'project_id': self.site.id, 'markup_percent': 20, 'line_ids': [
            (0, 0, {'name': 'Excavation', 'quantity': 200, 'material_rate': 10})]})
        boq.action_submit()
        boq.action_approve()
        bill = self.env['construction.ra.bill'].create({'project_id': self.site.id, 'partner_id': self.client.id})
        self.assertEqual((bill.bill_type, bill.retention_percent), ('client', 10))
        bill.action_load_boq()
        bill.action_load_boq()
        self.assertEqual((len(bill.line_ids), bill.line_ids.rate), (1, 12))
        bill.line_ids.qty = 100
        bill.action_submit()
        bill.action_approve()
        inv = bill.move_id
        self.assertEqual((inv.move_type, inv.amount_total), ('out_invoice', 1080))
        self.assertEqual(self.site.billed_to_client, 1200)
        ret = inv.invoice_line_ids.filtered(lambda l: l.price_unit < 0)
        self.assertEqual(ret.account_id, self.env.company.construction_retention_receivable_id)
        with self.assertRaises(UserError):
            inv.invoice_date = inv.date
            inv.action_post()
            bill.action_cancel()
