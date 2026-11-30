from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class ConstructionEquipment(models.Model):
    _name = 'construction.equipment'
    _description = 'Construction Equipment'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'code'
    _sql_constraints = [
        ('code_uniq', 'unique(code, company_id)', 'The equipment code must be unique.'),
    ]

    name = fields.Char(required=True)
    code = fields.Char(required=True, copy=False)
    category = fields.Selection([('excavator', 'Excavator'), ('loader', 'Loader / Dozer'), ('crane', 'Crane'), ('mixer', 'Mixer / Batching'),
                                 ('truck', 'Truck / Dumper'), ('compactor', 'Roller / Compactor'), ('generator', 'Generator'),
                                 ('pump', 'Pump'), ('other', 'Other')], default='other', required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    ownership = fields.Selection([('owned', 'Owned'), ('rented', 'Rented')], default='owned', required=True, tracking=True)
    vendor_id = fields.Many2one('res.partner', 'Rented From')
    rent_rate = fields.Monetary('Rent Rate')
    rent_period = fields.Selection([('hour', 'per Hour'), ('day', 'per Day'), ('month', 'per Month')], default='hour')
    hourly_cost = fields.Monetary('Cost per Hour', help='Charged to the site for each working hour (owned equipment).')
    serial = fields.Char('Serial / Reg. No.')
    site_id = fields.Many2one('project.project', 'Current Site', tracking=True, domain=[('is_construction', '=', True)])
    state = fields.Selection([('available', 'Available'), ('on_site', 'On Site'), ('maintenance', 'In Maintenance'),
                              ('breakdown', 'Breakdown')], default='available', tracking=True)
    hour_meter = fields.Float('Hour Meter', readonly=True)
    service_interval = fields.Float('Service Every (h)', default=250)
    next_service = fields.Float('Next Service at (h)', default=250)
    service_due = fields.Boolean(compute='_compute_service_due', store=True)
    log_ids = fields.One2many('construction.equipment.log', 'equipment_id')
    maintenance_ids = fields.One2many('construction.equipment.maintenance', 'equipment_id')
    transfer_ids = fields.One2many('construction.equipment.transfer', 'equipment_id')
    active = fields.Boolean(default=True)


    @api.depends('hour_meter', 'next_service', 'service_interval')
    def _compute_service_due(self):
        for rec in self:
            rec.service_due = bool(rec.service_interval) and rec.hour_meter >= rec.next_service

    def _hour_rate(self):
        self.ensure_one()
        if self.ownership == 'rented' and self.rent_period == 'hour':
            return self.rent_rate
        return self.hourly_cost

    def _notify_service(self):
        todo = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        for rec in self.filtered('service_due'):
            summary = self.env._('Service due at %s h', rec.next_service)
            if not rec.activity_ids.filtered(lambda a: a.summary == summary):
                rec.activity_schedule(activity_type_id=todo.id if todo else False, summary=summary, user_id=self.env.uid)

    def action_create_rental_bill(self, date_from, date_to):
        """Vendor bill for the rent of a period. Hourly rent is already booked on the site by the usage logs;
        daily or monthly rent is booked on the current site by this bill."""
        self.ensure_one()
        if self.ownership != 'rented' or not self.vendor_id:
            raise UserError(self.env._('Only rented equipment with a supplier can be billed.'))
        logs = self.log_ids.filtered(lambda l: date_from <= l.date <= date_to)
        qty = {'hour': sum(logs.mapped('hours')), 'day': len(set(logs.mapped('date'))), 'month': 1.0}[self.rent_period]
        return self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.vendor_id.id, 'ref': '%s %s - %s' % (self.code, date_from, date_to),
            'invoice_line_ids': [(0, 0, {'name': self.env._('Rent of %(e)s from %(f)s to %(t)s', e=self.display_name, f=date_from, t=date_to),
                                         'quantity': qty, 'price_unit': self.rent_rate,
                                         **({} if self.rent_period == 'hour' or not self.site_id else {
                                             'construction_project_id': self.site_id.id,
                                             'cost_code_id': self.env.ref('construction_project_control.cc_0601').id})})]})

    def action_open_transfer(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'construction.equipment.transfer', 'view_mode': 'form', 'target': 'new',
                'context': {'default_equipment_id': self.id}}


class ConstructionEquipmentTransfer(models.Model):
    _name = 'construction.equipment.transfer'
    _description = 'Equipment Transfer'
    _order = 'date desc, id desc'

    equipment_id = fields.Many2one('construction.equipment', required=True, ondelete='cascade')
    from_site_id = fields.Many2one('project.project', 'From', readonly=True)
    to_site_id = fields.Many2one('project.project', 'To Site', domain=[('is_construction', '=', True)],
                                 help='Leave empty to send the equipment back to the yard.')
    date = fields.Date(default=fields.Date.context_today, required=True)
    note = fields.Char()

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        for rec in recs:
            eq = rec.equipment_id
            if eq.state in ('maintenance', 'breakdown'):
                raise UserError(self.env._('%s is not working and cannot be moved.', eq.display_name))
            rec.from_site_id = eq.site_id
            eq.write({'site_id': rec.to_site_id.id, 'state': 'on_site' if rec.to_site_id else 'available'})
        return recs


class ConstructionEquipmentLog(models.Model):
    _name = 'construction.equipment.log'
    _description = 'Equipment Usage Log'
    _order = 'date desc, id desc'

    equipment_id = fields.Many2one('construction.equipment', required=True, ondelete='cascade', index=True)
    project_id = fields.Many2one('project.project', 'Site', required=True, domain=[('is_construction', '=', True)])
    phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', project_id)]")
    company_id = fields.Many2one(related='equipment_id.company_id', store=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(default=fields.Date.context_today, required=True)
    operator = fields.Char()
    meter_start = fields.Float('Meter Start')
    meter_end = fields.Float('Meter End')
    hours = fields.Float('Working Hours', compute='_compute_cost', store=True)
    idle_hours = fields.Float('Idle Hours')
    fuel_qty = fields.Float('Fuel (L)')
    fuel_price = fields.Monetary('Fuel Price / L')
    machine_cost = fields.Monetary(compute='_compute_cost', store=True)
    fuel_cost = fields.Monetary(compute='_compute_cost', store=True)
    total_cost = fields.Monetary(compute='_compute_cost', store=True)
    work_done = fields.Char()

    @api.onchange('equipment_id')
    def _onchange_equipment(self):
        if self.equipment_id:
            self.project_id = self.equipment_id.site_id or self.project_id
            self.meter_start = self.equipment_id.hour_meter

    @api.constrains('meter_start', 'meter_end')
    def _check_meter(self):
        for rec in self:
            if rec.meter_end < rec.meter_start:
                raise ValidationError(self.env._('The meter end reading cannot be lower than the start.'))

    @api.depends('meter_start', 'meter_end', 'fuel_qty', 'fuel_price', 'equipment_id')
    def _compute_cost(self):
        for rec in self:
            rec.hours = rec.meter_end - rec.meter_start
            rec.machine_cost = rec.hours * rec.equipment_id._hour_rate() if rec.equipment_id else 0.0
            rec.fuel_cost = rec.fuel_qty * rec.fuel_price
            rec.total_cost = rec.machine_cost + rec.fuel_cost

    def _sync_cost(self):
        ref = self.env.ref
        use, fuel = ref('construction_project_control.cc_0601', False), ref('construction_project_control.cc_0602', False)
        vals = []
        for rec in self.exists():
            base = {'project_id': rec.project_id.id, 'phase_id': rec.phase_id.id, 'cost_type': 'equipment', 'res_id': rec.id,
                    'date': rec.date, 'company_id': rec.company_id.id}
            vals += [dict(base, cost_code_id=use.id, amount=rec.machine_cost, name='%s %s h' % (rec.equipment_id.code, rec.hours)),
                     dict(base, cost_code_id=fuel.id, amount=rec.fuel_cost, name='%s fuel %s L' % (rec.equipment_id.code, rec.fuel_qty))]
        self.env['construction.cost.ledger']._sync_source(self, 'actual', vals)
        for eq in self.exists().equipment_id:
            eq.hour_meter = max(eq.log_ids.mapped('meter_end') or [eq.hour_meter])
        self.exists().equipment_id._notify_service()

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._sync_cost()
        return recs

    def write(self, vals):
        res = super().write(vals)
        self._sync_cost()
        return res

    def unlink(self):
        self.env['construction.cost.ledger'].sudo().search([('res_model', '=', self._name), ('res_id', 'in', self.ids)]).unlink()
        return super().unlink()


class ConstructionEquipmentMaintenance(models.Model):
    _name = 'construction.equipment.maintenance'
    _description = 'Equipment Maintenance'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'

    equipment_id = fields.Many2one('construction.equipment', required=True, ondelete='cascade', index=True)
    kind = fields.Selection([('service', 'Service'), ('breakdown', 'Breakdown')], default='service', required=True)
    date = fields.Date(default=fields.Date.context_today, required=True)
    description = fields.Char(required=True)
    vendor_id = fields.Many2one('res.partner', 'Workshop')
    project_id = fields.Many2one('project.project', 'Charge to Site', domain=[('is_construction', '=', True)])
    company_id = fields.Many2one(related='equipment_id.company_id', store=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    cost = fields.Monetary()
    downtime_hours = fields.Float('Downtime (h)')
    state = fields.Selection([('open', 'Open'), ('done', 'Done')], default='open', tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        for rec in recs:
            rec.project_id = rec.project_id or rec.equipment_id.site_id
            rec.equipment_id.state = 'breakdown' if rec.kind == 'breakdown' else 'maintenance'
        return recs

    def action_done(self):
        for rec in self:
            rec.state = 'done'
            eq = rec.equipment_id
            if not eq.maintenance_ids.filtered(lambda m: m.state == 'open'):
                eq.state = 'on_site' if eq.site_id else 'available'
            if rec.kind == 'service':
                eq.next_service = eq.hour_meter + eq.service_interval
        code = self.env.ref('construction_project_control.cc_0603', False)
        vals = [{'project_id': r.project_id.id, 'cost_type': 'equipment', 'cost_code_id': code.id, 'res_id': r.id, 'date': r.date,
                 'amount': r.cost, 'name': '%s - %s' % (r.equipment_id.code, r.description), 'company_id': r.company_id.id}
                for r in self if r.project_id]
        self.env['construction.cost.ledger']._sync_source(self, 'actual', vals)


class ProjectProjectEquipment(models.Model):
    _inherit = 'project.project'

    equipment_count = fields.Integer(compute='_compute_equipment_count')

    def _compute_equipment_count(self):
        counts = dict(self.env['construction.equipment']._read_group([('site_id', 'in', self.ids)], ['site_id'], ['__count']))
        for rec in self:
            rec.equipment_count = counts.get(rec, 0)

    def action_view_equipment(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('Equipment'), 'res_model': 'construction.equipment',
                'view_mode': 'list,form', 'domain': [('site_id', '=', self.id)]}


class ConstructionRentalBillWizard(models.TransientModel):
    _name = 'construction.rental.bill.wizard'
    _description = 'Equipment Rental Bill'

    equipment_id = fields.Many2one('construction.equipment', required=True)
    date_from = fields.Date(required=True, default=lambda s: fields.Date.context_today(s).replace(day=1))
    date_to = fields.Date(required=True, default=fields.Date.context_today)

    def action_create(self):
        move = self.equipment_id.action_create_rental_bill(self.date_from, self.date_to)
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'res_id': move.id, 'view_mode': 'form'}
