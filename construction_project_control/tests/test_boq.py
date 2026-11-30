import base64

from odoo.tools.binary import BinaryBytes
import inspect

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestBoq(TransactionCase):

    def setUp(self):
        super().setUp()
        self.site = self.env['project.project'].create({'name': 'Tower B', 'is_construction': True})
        self.cc = self.env.ref('construction_project_control.cc_0202')
        self.boq = self.env['construction.boq'].create({'title': 'Civil works', 'project_id': self.site.id, 'markup_percent': 10,
            'line_ids': [(0, 0, {'display_type': 'line_section', 'name': 'Concrete'}),
                         (0, 0, {'name': 'RCC slab', 'cost_code_id': self.cc.id, 'quantity': 10, 'material_rate': 100,
                                 'labour_rate': 30, 'equipment_rate': 20})]})

    def _budget(self):
        return self.env['construction.cost.ledger'].search([('project_id', '=', self.site.id), ('entry_type', '=', 'budget')])

    def test_totals_workflow_budget_revision(self):
        b = self.boq
        self.assertTrue(b.name.startswith('BOQ/'))
        self.assertEqual((b.total_material, b.total_labour, b.total_equipment, b.total_cost), (1000, 300, 200, 1500))
        self.assertEqual((b.margin_amount, b.tender_price), (150, 1650))
        with self.assertRaises(UserError):
            b.action_approve()  # must be reviewed first
        b.action_submit()
        b.action_approve()
        self.assertEqual(sum(self._budget().mapped('amount')), 1500)
        self.assertEqual(len(self._budget()), 3)
        with self.assertRaises(UserError):
            b.action_approve()  # no double budget
        self.assertEqual((self.site.budget_total, self.site.tender_total, self.site.boq_count), (1500, 1650, 1))

        rev = self.env['construction.boq'].browse(b.action_revise()['res_id'])
        self.assertEqual((rev.revision, rev.previous_id, rev.state, rev.total_cost), (1, b, 'draft', 1500))
        self.assertTrue(rev.name.endswith('-R1'))
        rev.line_ids.filtered('cost_code_id').quantity = 20
        rev.action_submit()
        rev.action_approve()
        self.assertEqual(b.state, 'superseded')
        self.assertEqual(sum(self._budget().mapped('amount')), 3000)
        self.assertEqual(self.site.budget_total, 3000)

    def test_excel_import_export_and_print(self):
        b = self.boq
        res = b.action_export_xlsx()
        self.assertIn('/web/content/', res['url'])
        csv = 'Item,Description,Cost Code,Unit,Quantity,Material Rate,Labour Rate,Equipment Rate,Subcontract Rate,Overhead Rate\n' \
              ',Finishes,,,,,,,,\n2.1,Floor tiles,0501,Units,50,"1,200",100,,,\n'
        wiz = self.env['construction.boq.import'].create({'boq_id': b.id, 'filename': 'boq.csv',
                                                          'file': BinaryBytes(csv.encode())})
        wiz.action_import()
        tiles = b.line_ids.filtered(lambda l: l.name == 'Floor tiles')
        self.assertEqual((tiles.quantity, tiles.unit_rate, tiles.total, tiles.cost_code_id.code), (50, 1300, 65000, '0501'))
        self.assertTrue(b.line_ids.filtered(lambda l: l.display_type == 'line_section' and l.name == 'Finishes'))
        self.assertEqual(b.total_cost, 66500)
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            openpyxl = None
        if openpyxl:
            att = self.env['ir.attachment'].browse(int(res['url'].split('/')[3].split('?')[0]))
            wiz2 = self.env['construction.boq.import'].create({'boq_id': b.id, 'filename': 'boq.xlsx', 'file': BinaryBytes(bytes(att.raw.content))})
            wiz2.action_import()
            self.assertEqual(len(b.line_ids.filtered(lambda l: l.name == 'RCC slab')), 2)
        report = self.env.ref('construction_project_control.action_report_boq')
        new_api = 'report_ref' in inspect.signature(report._render_qweb_html).parameters
        html = report._render_qweb_html(*((report.report_name, b.ids) if new_api else (b.ids,)))[0]
        self.assertIn(b'Floor tiles', html)
        b.action_submit()
        with self.assertRaises(UserError):
            b.import_rows([['', 'Late item', '', '', 1, 1]])
