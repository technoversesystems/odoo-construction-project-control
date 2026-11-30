from datetime import date

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestQuality(TransactionCase):

    def setUp(self):
        super().setUp()
        self.site = self.env['project.project'].create({'name': 'Tower M', 'is_construction': True, 'contract_value': 10000,
                                                        'consultant_id': self.env['res.partner'].create({'name': 'Consult Co'}).id})

    def test_inspection_snags(self):
        insp = self.env['construction.inspection'].create({'project_id': self.site.id, 'location': 'Slab L2',
                                                          'checklist_id': self.env.ref('construction_project_control.checklist_concrete').id})
        insp._onchange_checklist()
        self.assertEqual(len(insp.line_ids), 7)
        with self.assertRaises(UserError):
            insp.action_done()
        insp.line_ids.result = 'pass'
        insp.line_ids[1].write({'result': 'fail', 'remark': 'missing bars'})
        self.assertEqual(insp.result, 'fail')
        insp.action_done()
        snag = insp.snag_ids
        self.assertEqual((len(snag), snag.location), (1, 'Slab L2'))
        self.assertIn('missing bars', snag.description)
        self.assertEqual(self.site.open_snag_count, 1)
        with self.assertRaises(UserError):
            snag.action_verify()
        snag.action_fixed()
        snag.action_verify()
        self.assertEqual(self.site.open_snag_count, 0)

    def test_incident_drawing_rfi(self):
        inc = self.env['construction.incident'].create({'project_id': self.site.id, 'kind': 'injury', 'description': 'Fall'})
        self.assertTrue(inc.name.startswith('HSE/'))
        self.assertTrue(inc.activity_ids)
        with self.assertRaises(UserError):
            inc.action_close()
        inc.corrective_action = 'Guard rails'
        inc.action_close()

        d = self.env['construction.drawing'].create({'number': 'A-101', 'title': 'Ground plan', 'project_id': self.site.id})
        d2 = self.env['construction.drawing'].browse(d.action_new_revision()['res_id'])
        d3 = self.env['construction.drawing'].browse(d2.action_new_revision()['res_id'])
        self.assertEqual((d.status, d2.status, d3.revision, d3.previous_id), ('superseded', 'superseded', '2', d2))
        self.assertEqual(d3.display_name, 'A-101 Rev 2 - Ground plan')

        rfi = self.env['construction.rfi'].create({'project_id': self.site.id, 'subject': 'Beam size', 'question': '<p>B1 size?</p>',
                                                   'date_due': date(2020, 1, 1)})
        rfi._onchange_project()
        self.assertEqual(rfi.partner_id, self.site.consultant_id)
        self.assertTrue(rfi.overdue)
        self.assertIn(rfi, self.env['construction.rfi'].search([('overdue', '=', True)]))
        with self.assertRaises(UserError):
            rfi.action_answer()
        rfi.answer = '<p>300x600</p>'
        rfi.action_answer()
        self.assertFalse(rfi.overdue)
        self.assertNotIn(rfi, self.env['construction.rfi'].search([('overdue', '=', True)]))

    def test_variation(self):
        vo = self.env['construction.variation'].create({'project_id': self.site.id, 'title': 'Extra balcony', 'days_impact': 10,
                                                        'line_ids': [(0, 0, {'name': 'RCC balcony', 'quantity': 5, 'rate': 300})]})
        self.assertEqual(vo.amount, 1500)
        with self.assertRaises(UserError):
            vo.action_approve()
        vo.action_submit()
        vo.action_approve('Mr. Owner')
        self.assertEqual((self.site.contract_value, self.site.variation_amount, vo.approved_by_client), (11500, 1500, 'Mr. Owner'))
