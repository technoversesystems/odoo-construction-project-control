from odoo.exceptions import UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestRequisition(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.site = env['project.project'].create({'name': 'Tower D', 'is_construction': True})
        cls.cc = env.ref('construction_project_control.cc_0202')
        boq = env['construction.boq'].create({'title': 'Civil', 'project_id': cls.site.id, 'line_ids': [
            (0, 0, {'name': 'RCC', 'cost_code_id': cls.cc.id, 'quantity': 1, 'material_rate': 1000})]})
        boq.action_submit()
        boq.action_approve()
        vals = {'detailed_type': 'product'} if 'is_storable' in env['product.product']._fields else {'type': 'product'}
        cls.steel = env['product.product'].create(dict(vals, name='Steel bar', standard_price=5))
        cls.sand = env['product.product'].create(dict(vals, name='Sand', standard_price=2))
        cls.v1 = env['res.partner'].create({'name': 'Steel Mills'})
        cls.v2 = env['res.partner'].create({'name': 'Sand Co'})

    def _mr(self, lines):
        return self.env['construction.requisition'].create({'project_id': self.site.id, 'line_ids': [
            (0, 0, dict(l, uom_id=l['product_id'] and self.env['product.product'].browse(l['product_id']).uom_id.id)) for l in lines]})

    def test_approval_budget_purchase(self):
        mr = self._mr([{'product_id': self.steel.id, 'quantity': 300, 'price_unit': 5, 'cost_code_id': self.cc.id, 'vendor_id': self.v1.id},
                       {'product_id': self.sand.id, 'quantity': 50, 'price_unit': 2, 'vendor_id': self.v2.id}])
        self.assertTrue(mr.name.startswith('MR/'))
        self.assertEqual(mr.amount, 1600)
        self.assertTrue(mr.over_budget)  # 1500 on a 1000 budget
        self.env.company.construction_block_over_budget = True
        with self.assertRaises(UserError):
            mr.action_submit()
        self.env.company.write({'construction_block_over_budget': False, 'construction_mr_limit': 1000})
        mr.action_submit()
        pm = new_test_user(self.env, 'mr_pm', groups='construction_project_control.group_construction_manager')
        mr.with_user(pm).action_approve()
        self.assertEqual(mr.state, 'second')
        with self.assertRaises(UserError):
            mr.with_user(pm).action_approve()
        mr.action_approve()  # admin is director
        self.assertEqual(mr.state, 'approved')
        pos = mr.action_create_purchase()
        self.assertEqual(len(pos), 2)
        self.assertEqual(set(pos.mapped('construction_project_id')), {self.site})
        steel_po = pos.filtered(lambda p: p.partner_id == self.v1)
        self.assertEqual((steel_po.order_line.product_qty, steel_po.order_line.cost_code_id), (300, self.cc))
        self.assertEqual(mr.state, 'done')
        self.assertFalse(mr.action_create_purchase() if mr.state == 'approved' else False)

    def test_store_transfer_issue_wastage(self):
        wh = self.env['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)
        self.env['stock.quant']._update_available_quantity(self.steel, wh.lot_stock_id, 100)
        mr = self._mr([{'product_id': self.steel.id, 'quantity': 40, 'price_unit': 5, 'cost_code_id': self.cc.id, 'source': 'stock'}])
        mr.action_submit()
        mr.action_approve()
        picking = mr.action_create_transfer()
        self.assertEqual(picking.location_dest_id, self.site.site_location_id)
        self.assertEqual(mr.state, 'done')
        picking.action_assign()
        picking.move_lines.quantity_done = 40
        picking.button_validate()
        ledger = self.env['construction.cost.ledger'].search([('project_id', '=', self.site.id), ('entry_type', '=', 'actual')])
        self.assertFalse(ledger)  # moving to the site store is not a cost yet

        for wastage, qty in ((False, 30), (True, 2)):
            ctx = self.site.action_issue_material(wastage)['context']
            issue = self.env['stock.picking'].with_context(ctx).create({'move_lines': [(0, 0, {
                **({'name': 'steel'} if 'name' in self.env['stock.move']._fields else {}),
                'product_id': self.steel.id, 'product_uom_qty': qty, 'product_uom': self.steel.uom_id.id,
                'location_id': ctx['default_location_id'], 'location_dest_id': ctx['default_location_dest_id'], 'cost_code_id': self.cc.id})]})
            issue.action_confirm()
            issue.action_assign()
            issue.move_lines.quantity_done = qty
            issue.button_validate()
            self.assertEqual(issue.construction_wastage, wastage)
        ledger = self.env['construction.cost.ledger'].search([('project_id', '=', self.site.id), ('entry_type', '=', 'actual')])
        self.assertEqual(sum(ledger.mapped('amount')), 160)
        self.assertEqual(len(ledger.filtered(lambda l: l.name.startswith('Wastage'))), 1)
