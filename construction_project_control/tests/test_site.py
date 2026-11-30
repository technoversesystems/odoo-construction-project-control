from datetime import date

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSite(TransactionCase):

    def test_site_phases_progress(self):
        P = self.env['project.project']
        site = P.create({'name': 'Tower A', 'is_construction': True, 'latitude': 24.86, 'longitude': 67.01})
        self.assertTrue(site.site_code.startswith('SITE-'))
        self.assertIn('24.86,67.01', site.map_url)
        other = P.create({'name': 'Office'})
        self.assertFalse(other.site_code)
        other.is_construction = True
        self.assertTrue(other.site_code and other.site_code != site.site_code)

        Ph = self.env['construction.phase']
        found = Ph.create({'name': 'Foundation', 'project_id': site.id, 'weight': 3})
        frame = Ph.create({'name': 'Frame', 'project_id': site.id, 'weight': 1, 'progress_mode': 'manual',
                           'manual_progress': 40})
        T = self.env['project.task']
        t1 = T.create({'name': 'Excavation', 'project_id': site.id, 'phase_id': found.id})
        T.create({'name': 'Footings', 'project_id': site.id, 'phase_id': found.id})
        self.assertEqual((found.progress, found.task_count), (0, 2))
        t1.stage_id = self.env['project.task.type'].create({'name': 'Done', 'fold': True, 'project_ids': [(4, site.id)]})
        self.assertEqual(found.progress, 50)
        self.assertEqual(frame.progress, 40)
        self.assertAlmostEqual(site.site_progress, (50 * 3 + 40) / 4)
        self.assertEqual(site.phase_count, 2)
        self.assertEqual(site.action_view_phases()['domain'], [('project_id', '=', site.id)])

        with self.assertRaises(ValidationError):
            Ph.create({'name': 'Bad', 'project_id': site.id, 'date_start': date(2030, 5, 2), 'date_end': date(2030, 5, 1)})
        with self.assertRaises(ValidationError):
            frame.manual_progress = 120

    def test_cost_codes(self):
        C = self.env['construction.cost.code']
        self.assertGreaterEqual(C.search_count([]), 40)
        conc = self.env.ref('construction_project_control.cc_0202')
        self.assertEqual(conc.display_name, '[0202] Reinforced concrete')
        self.assertEqual(conc.parent_id.code, '02')
        self.assertIn(conc.id, [r[0] for r in C.name_search('0202')])
        self.assertIn(conc, C.search([('parent_id', 'child_of', conc.parent_id.id)]))
