from datetime import date

from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestEquipment(TransactionCase):

    def test_equipment_flow(self):
        env = self.env
        site = env['project.project'].create({'name': 'Tower J', 'is_construction': True})
        site2 = env['project.project'].create({'name': 'Tower K', 'is_construction': True})
        exc = env['construction.equipment'].create({'name': 'Excavator CAT 320', 'code': 'EX-01', 'hourly_cost': 40,
                                                    'service_interval': 10, 'next_service': 10})
        env['construction.equipment.transfer'].create({'equipment_id': exc.id, 'to_site_id': site.id})
        self.assertEqual((exc.site_id, exc.state, site.equipment_count), (site, 'on_site', 1))

        Log = env['construction.equipment.log']
        log = Log.create({'equipment_id': exc.id, 'project_id': site.id, 'meter_start': 0, 'meter_end': 8,
                          'fuel_qty': 50, 'fuel_price': 2})
        self.assertEqual((log.hours, log.machine_cost, log.fuel_cost, exc.hour_meter), (8, 320, 100, 8))
        ledger = lambda: env['construction.cost.ledger'].search([('project_id', '=', site.id)])  # noqa: E731
        self.assertEqual((sum(ledger().mapped('amount')), set(ledger().mapped('cost_type'))), (420, {'equipment'}))
        with self.assertRaises(ValidationError):
            Log.create({'equipment_id': exc.id, 'project_id': site.id, 'meter_start': 8, 'meter_end': 5})
        Log.create({'equipment_id': exc.id, 'project_id': site.id, 'meter_start': 8, 'meter_end': 12})
        self.assertTrue(exc.service_due)
        self.assertEqual(len(exc.activity_ids), 1)
        log.unlink()
        self.assertEqual(sum(ledger().mapped('amount')), 160)

        m = env['construction.equipment.maintenance'].create({'equipment_id': exc.id, 'kind': 'breakdown',
                                                              'description': 'Hydraulic leak', 'cost': 300})
        self.assertEqual((exc.state, m.project_id), ('breakdown', site))
        with self.assertRaises(UserError):
            env['construction.equipment.transfer'].create({'equipment_id': exc.id, 'to_site_id': site2.id})
        m.action_done()
        self.assertEqual(exc.state, 'on_site')
        self.assertEqual(sum(ledger().mapped('amount')), 460)
        s = env['construction.equipment.maintenance'].create({'equipment_id': exc.id, 'description': '250h service'})
        s.action_done()
        self.assertEqual((exc.next_service, exc.service_due), (22, False))

    def test_rental_bill(self):
        env = self.env
        site = env['project.project'].create({'name': 'Tower L', 'is_construction': True})
        crane = env['construction.equipment'].create({'name': 'Mobile crane', 'code': 'CR-01', 'ownership': 'rented',
                                                      'vendor_id': env['res.partner'].create({'name': 'Crane Hire'}).id,
                                                      'rent_rate': 100, 'rent_period': 'day', 'site_id': site.id})
        for d, end in ((date(2030, 3, 1), 6), (date(2030, 3, 1), 9), (date(2030, 3, 2), 14)):
            env['construction.equipment.log'].create({'equipment_id': crane.id, 'project_id': site.id, 'date': d,
                                                      'meter_start': end - 3, 'meter_end': end})
        bill = crane.action_create_rental_bill(date(2030, 3, 1), date(2030, 3, 31))
        self.assertEqual((bill.move_type, bill.amount_untaxed), ('in_invoice', 200))
        self.assertEqual(bill.invoice_line_ids.construction_project_id, site)  # daily rent is costed by the bill
        bill.invoice_date = bill.date
        bill.action_post()
        self.assertEqual(sum(env['construction.cost.ledger'].search([('project_id', '=', site.id)]).mapped('amount')), 200)
