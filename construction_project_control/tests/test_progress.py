from datetime import timedelta

from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestProgress(TransactionCase):

    def test_work_order_dpr_boq_progress_labour(self):
        env = self.env
        site = env['project.project'].create({'name': 'Tower E', 'is_construction': True, 'site_stage': 'execution'})
        phase = env['construction.phase'].create({'name': 'Structure', 'project_id': site.id, 'progress_mode': 'boq'})
        boq = env['construction.boq'].create({'title': 'Slab', 'project_id': site.id, 'phase_id': phase.id, 'line_ids': [
            (0, 0, {'name': 'RCC slab', 'quantity': 100, 'material_rate': 10}),
            (0, 0, {'name': 'Plaster', 'quantity': 50, 'material_rate': 20})]})
        boq.action_submit()
        boq.action_approve()
        slab = boq.line_ids[0]
        wo = env['construction.work.order'].create({'title': 'Slab casting', 'project_id': site.id,
                                                    'line_ids': [(0, 0, {'boq_line_id': slab.id, 'name': 'RCC slab', 'planned_qty': 100})]})
        wo.action_start()
        dpr = env['construction.dpr'].create({
            'project_id': site.id, 'weather': 'hot',
            'work_ids': [(0, 0, {'work_order_line_id': wo.line_ids.id, 'boq_line_id': slab.id, 'name': 'Casting', 'qty': 40})],
            'labour_ids': [(0, 0, {'trade': 'Mason', 'count': 5, 'daily_wage': 100}),
                           (0, 0, {'trade': 'Helper', 'count': 10, 'daily_wage': 50, 'overtime_hours': 2, 'overtime_rate': 10})]})
        self.assertTrue(dpr.name.startswith('DPR/'))
        self.assertEqual((dpr.labour_count, dpr.labour_cost), (15, 500 + 700))
        self.assertEqual(wo.progress, 0)  # not approved yet
        with self.assertRaises(UserError):
            dpr.action_approve()
        dpr.action_submit()
        dpr.action_approve()
        self.assertEqual((wo.line_ids.done_qty, wo.progress), (40, 40))
        self.assertEqual(slab.progress, 40)
        self.assertAlmostEqual(boq.progress, 1000 * 40 / 2000)
        self.assertAlmostEqual(phase.progress, 20)
        ledger = env['construction.cost.ledger'].search([('res_model', '=', 'construction.dpr'), ('res_id', '=', dpr.id)])
        self.assertEqual((sum(ledger.mapped('amount')), set(ledger.mapped('cost_type'))), (1200, {'labour'}))
        dpr.action_draft()
        self.assertFalse(ledger.exists())
        self.assertEqual(slab.progress, 0)
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.cr.savepoint():
            env['construction.dpr'].create({'project_id': site.id})

    def test_missing_report_reminder(self):
        site = self.env['project.project'].create({'name': 'Tower F', 'is_construction': True, 'site_stage': 'execution'})
        quiet = self.env['project.project'].create({'name': 'Tower G', 'is_construction': True, 'site_stage': 'execution'})
        self.env['construction.dpr'].create({'project_id': quiet.id, 'date': fields.Date.today() - timedelta(days=1)})
        self.env['construction.dpr']._cron_missing_reports()
        self.env['construction.dpr']._cron_missing_reports()
        self.assertEqual(len(site.activity_ids.filtered(lambda a: 'Daily report missing' in a.summary)), 1)
        self.assertFalse(quiet.activity_ids)
