from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestJobCost(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.site = env['project.project'].create({'name': 'Tower C', 'is_construction': True})
        cls.cc = env.ref('construction_project_control.cc_0202')
        boq = env['construction.boq'].create({'title': 'Civil', 'project_id': cls.site.id, 'line_ids': [
            (0, 0, {'name': 'RCC', 'cost_code_id': cls.cc.id, 'quantity': 1, 'material_rate': 1000})]})
        boq.action_submit()
        boq.action_approve()
        cls.vendor = env['res.partner'].create({'name': 'Cement Supplier'})
        cls.cement = env['product.product'].create({'name': 'Cement bag', 'standard_price': 10, 'detailed_type': 'product'}
                                                   if 'is_storable' in env['product.product']._fields else
                                                   {'name': 'Cement bag', 'standard_price': 10, 'type': 'product'})

    def _ledger(self, kind):
        return sum(self.env['construction.cost.ledger'].search([('project_id', '=', self.site.id), ('entry_type', '=', kind)]).mapped('amount'))

    def test_purchase_bill_overrun(self):
        po = self.env['purchase.order'].create({'partner_id': self.vendor.id, 'construction_project_id': self.site.id, 'order_line': [
            (0, 0, {'product_id': self.cement.id, 'product_qty': 100, 'price_unit': 9, 'cost_code_id': self.cc.id})]})
        po.button_confirm()
        self.assertEqual(self._ledger('committed'), 900)
        self.assertEqual((self.site.cost_budget, self.site.cost_committed, self.site.cost_remaining), (1000, 900, 100))
        po.order_line.qty_received = 100
        po.action_create_invoice()
        bill = po.invoice_ids
        self.assertEqual(bill.invoice_line_ids.construction_project_id, self.site)
        bill.invoice_date = bill.date
        bill.action_post()
        self.assertEqual((self._ledger('actual'), self._ledger('committed')), (900, 0))
        bill.button_draft()
        self.assertEqual((self._ledger('actual'), self._ledger('committed')), (0, 900))
        # a second order breaks the budget: the site engineer gets one warning activity
        po2 = po.copy()
        po2.button_confirm()
        self.assertTrue(self.site.cost_overrun)
        acts = self.site.activity_ids.filtered(lambda a: 'Over budget' in (a.summary or ''))
        self.assertEqual(len(acts), 1)
        po2.button_cancel()
        self.assertEqual(self._ledger('committed'), 900)

    def test_stock_issue_and_timesheet(self):
        wh = self.env['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)
        self.env['stock.quant']._update_available_quantity(self.cement, wh.lot_stock_id, 50)
        picking = self.env['stock.picking'].create({
            'picking_type_id': wh.out_type_id.id, 'location_id': wh.lot_stock_id.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id, 'construction_project_id': self.site.id,
            'move_lines': [(0, 0, {**({'name': 'cement'} if 'name' in self.env['stock.move']._fields else {}), 'product_id': self.cement.id, 'product_uom_qty': 20,
                                 'product_uom': self.cement.uom_id.id, 'location_id': wh.lot_stock_id.id,
                                 'location_dest_id': self.env.ref('stock.stock_location_customers').id, 'cost_code_id': self.cc.id})]})
        picking.action_confirm()
        picking.action_assign()
        picking.move_lines.quantity_done = 20
        picking.button_validate()
        self.assertEqual(self._ledger('actual'), 200)

        emp = self.env['hr.employee'].create({'name': 'Mason', 'timesheet_cost': 15})
        ts = self.env['account.analytic.line'].create({'name': 'Brick work', 'project_id': self.site.id, 'employee_id': emp.id,
                                                       'unit_amount': 4})
        self.assertEqual(self._ledger('actual'), 260)
        labour = self.env['construction.cost.ledger'].search([('res_model', '=', 'account.analytic.line'), ('res_id', '=', ts.id)])
        self.assertEqual((labour.cost_type, labour.cost_code_id.code), ('labour', '0801'))
        ts.unit_amount = 2
        self.assertEqual(self._ledger('actual'), 230)
        ts.unlink()
        self.assertEqual(self._ledger('actual'), 200)
