import inspect

from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestReportsPortal(HttpCase):

    def _html(self, xmlid, recs):
        report = self.env.ref(xmlid)
        new_api = 'report_ref' in inspect.signature(report._render_qweb_html).parameters
        return report._render_qweb_html(*((report.report_name, recs.ids) if new_api else (recs.ids,)))[0]

    def test_dashboard_reports_portal_mobile(self):
        env = self.env
        client = env['res.partner'].create({'name': 'Skyline Developers', 'email': 'sky@test.example'})
        site = env['project.project'].create({'name': 'Skyline Tower', 'is_construction': True, 'partner_id': client.id,
                                              'site_stage': 'execution', 'contract_value': 5000})
        boq = env['construction.boq'].create({'title': 'Main', 'project_id': site.id, 'line_ids': [
            (0, 0, {'name': 'Concrete', 'quantity': 10, 'material_rate': 100,
                    'cost_code_id': env.ref('construction_project_control.cc_0202').id})]})
        boq.action_submit()
        boq.action_approve()
        data = env['construction.dashboard'].get_data()
        row = [r for r in data['sites'] if r['id'] == site.id][0]
        self.assertEqual((row['budget'], row['contract']), (1000, 5000))
        self.assertGreaterEqual(data['kpi']['sites'], 1)

        self.assertIn(b'Reinforced concrete', self._html('construction_project_control.action_report_job_cost', site))
        self.assertIn('/web/content/', site.action_export_job_cost()['url'])
        bill = env['construction.ra.bill'].create({'project_id': site.id, 'partner_id': client.id})
        bill.action_load_boq()
        bill.line_ids.qty = 2
        self.assertIn(b'Running Account Bill', self._html('construction_project_control.action_report_ra_bill', bill))
        dpr = env['construction.dpr'].create({'project_id': site.id, 'work_ids': [(0, 0, {'name': 'Slab pour', 'qty': 5})]})
        self.assertIn(b'Slab pour', self._html('construction_project_control.action_report_dpr', dpr))

        # client portal: sees the site and approves a variation
        portal = new_test_user(env, 'sky_portal', password='sky_portal', groups='base.group_portal', partner_id=client.id)
        vo = env['construction.variation'].create({'project_id': site.id, 'title': 'Extra parking',
                                                   'line_ids': [(0, 0, {'name': 'Parking slab', 'quantity': 1, 'rate': 700})]})
        vo.action_submit()
        self.authenticate('sky_portal', 'sky_portal')
        self.assertIn('Skyline Tower', self.url_open('/my/sites').text)
        page = self.url_open('/my/sites/%s' % site.id)
        self.assertIn('Extra parking', page.text)
        res = self.url_open('/my/sites/%s/variation/%s/approve' % (site.id, vo.id), data={'csrf_token': self._csrf('/my/sites/%s' % site.id)})
        self.assertEqual(res.status_code, 200)
        vo.invalidate_cache()
        site.invalidate_cache()
        self.assertEqual((vo.state, site.contract_value, vo.approved_by_client), ('approved', 5700, portal.name))
        other = env['project.project'].create({'name': 'Hidden', 'is_construction': True})
        self.assertEqual(self.url_open('/my/sites/%s' % other.id).status_code, 404)

        # mobile daily report for a site engineer
        new_test_user(env, 'eng_mobile', password='eng_mobile', groups='construction_project_control.group_construction_user')
        self.authenticate('eng_mobile', 'eng_mobile')
        self.assertIn('Daily Site Report', self.url_open('/construction/dpr').text)
        env['construction.dpr'].search([('project_id', '=', site.id)]).unlink()
        res = self.url_open('/construction/dpr', data={'csrf_token': self._csrf('/construction/dpr'), 'site_id': site.id, 'workers': 12,
                                                       'work_done': 'Brickwork 2nd floor', 'weather': 'hot'},
                            files={'photos': ('site.png', b'\x89PNG\r\n\x1a\n', 'image/png')})
        self.assertIn('Saved as', res.text)
        dpr = env['construction.dpr'].search([('project_id', '=', site.id)])
        self.assertEqual((dpr.labour_count, dpr.weather, dpr.work_ids.name, len(dpr.photo_ids)), (12, 'hot', 'Brickwork 2nd floor', 1))

    def _csrf(self, url):
        return self.url_open(url).text.split('name="csrf_token" value="')[1].split('"')[0]
