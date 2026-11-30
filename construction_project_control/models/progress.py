from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError

WEATHER = [('clear', 'Clear'), ('cloudy', 'Cloudy'), ('hot', 'Very Hot'), ('rain', 'Rain'), ('storm', 'Storm / Stopped')]


class ConstructionWorkOrder(models.Model):
    _name = 'construction.work.order'
    _description = 'Construction Work Order'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(default='/', copy=False, readonly=True)
    title = fields.Char(required=True)
    project_id = fields.Many2one('project.project', 'Site', required=True, tracking=True, domain=[('is_construction', '=', True)])
    phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', project_id)]")
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    supervisor_id = fields.Many2one('res.users', 'Supervisor', default=lambda s: s.env.user, tracking=True)
    contractor_id = fields.Many2one('res.partner', 'Labour Contractor')
    date_start = fields.Date('Start', default=fields.Date.context_today)
    date_end = fields.Date('Finish')
    state = fields.Selection([('draft', 'Planned'), ('running', 'In Progress'), ('done', 'Completed'), ('cancel', 'Cancelled')],
                             default='draft', tracking=True)
    line_ids = fields.One2many('construction.work.order.line', 'work_order_id', copy=True)
    progress = fields.Float('Progress (%)', compute='_compute_progress', store=True)
    instructions = fields.Html()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('construction.work.order') or '/'
        return super().create(vals_list)

    @api.depends('line_ids.progress', 'line_ids.planned_qty')
    def _compute_progress(self):
        for rec in self:
            lines = rec.line_ids
            rec.progress = sum(l.progress for l in lines) / len(lines) if lines else 0.0

    def action_start(self):
        self.write({'state': 'running'})

    def action_done(self):
        self.write({'state': 'done', 'date_end': self.date_end or fields.Date.context_today(self)})

    def action_cancel(self):
        self.write({'state': 'cancel'})


class ConstructionWorkOrderLine(models.Model):
    _name = 'construction.work.order.line'
    _description = 'Work Order Item'

    work_order_id = fields.Many2one('construction.work.order', required=True, ondelete='cascade', index=True)
    boq_line_id = fields.Many2one('construction.boq.line', 'BOQ Item',
                                  domain="[('boq_id.project_id', '=', parent.project_id), ('display_type', '=', False), ('boq_id.state', '=', 'approved')]")
    name = fields.Char('Activity', required=True)
    uom_id = fields.Many2one('uom.uom', 'Unit')
    planned_qty = fields.Float('Planned Qty', default=1.0)
    done_qty = fields.Float('Done Qty', compute='_compute_done', store=True)
    progress = fields.Float('Progress (%)', compute='_compute_done', store=True)
    dpr_line_ids = fields.One2many('construction.dpr.work', 'work_order_line_id')

    @api.onchange('boq_line_id')
    def _onchange_boq_line(self):
        if self.boq_line_id:
            self.name = self.boq_line_id.name
            self.uom_id = self.boq_line_id.uom_id
            self.planned_qty = self.boq_line_id.quantity

    @api.depends('dpr_line_ids.qty', 'dpr_line_ids.dpr_id.state', 'planned_qty')
    def _compute_done(self):
        for l in self:
            l.done_qty = sum(l.dpr_line_ids.filtered(lambda d: d.dpr_id.state == 'approved').mapped('qty'))
            l.progress = min(100.0, 100.0 * l.done_qty / l.planned_qty) if l.planned_qty else 0.0


class ConstructionDpr(models.Model):
    _name = 'construction.dpr'
    _description = 'Daily Progress Report'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'
    _sql_constraints = [
        ('site_day_uniq', 'unique(project_id, date)', 'There is already a daily report for this site and day.'),
    ]

    name = fields.Char(default='/', copy=False, readonly=True)
    project_id = fields.Many2one('project.project', 'Site', required=True, tracking=True, domain=[('is_construction', '=', True)])
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(required=True, default=fields.Date.context_today, tracking=True)
    engineer_id = fields.Many2one('res.users', 'Site Engineer', default=lambda s: s.env.user)
    weather = fields.Selection(WEATHER, default='clear')
    temperature = fields.Float('Temperature (°C)')
    work_ids = fields.One2many('construction.dpr.work', 'dpr_id', 'Work Done', copy=False)
    labour_ids = fields.One2many('construction.dpr.labour', 'dpr_id', 'Labour', copy=True)
    labour_count = fields.Integer('Workers', compute='_compute_labour', store=True)
    labour_cost = fields.Monetary(compute='_compute_labour', store=True)
    equipment_note = fields.Text('Machinery on Site')
    material_note = fields.Text('Material Received')
    issues = fields.Text('Delays / Issues')
    safety_incidents = fields.Integer('Safety Incidents')
    safety_note = fields.Text('Safety Notes')
    photo_ids = fields.Many2many('ir.attachment', string='Site Photos')
    state = fields.Selection([('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved')], default='draft', tracking=True)


    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('construction.dpr') or '/'
        return super().create(vals_list)

    @api.depends('labour_ids.count', 'labour_ids.amount')
    def _compute_labour(self):
        for rec in self:
            rec.labour_count = sum(rec.labour_ids.mapped('count'))
            rec.labour_cost = sum(rec.labour_ids.mapped('amount'))

    def action_submit(self):
        if any(r.state != 'draft' for r in self):
            raise UserError(self.env._('Only draft reports can be submitted.'))
        self.write({'state': 'submitted'})

    def action_approve(self):
        if any(r.state != 'submitted' for r in self):
            raise UserError(self.env._('Only submitted reports can be approved.'))
        self.write({'state': 'approved'})
        self._sync_labour_cost()

    def action_draft(self):
        self.write({'state': 'draft'})
        self._sync_labour_cost()

    def _sync_labour_cost(self):
        default = self.env.ref('construction_project_control.cc_0802', raise_if_not_found=False)
        vals = [{'project_id': l.dpr_id.project_id.id, 'cost_type': 'labour', 'cost_code_id': (l.cost_code_id or default).id,
                 'res_id': l.dpr_id.id, 'date': l.dpr_id.date, 'amount': l.amount, 'company_id': l.dpr_id.company_id.id,
                 'name': '%s - %s' % (l.dpr_id.name, l.trade or l.contractor_id.name or '')}
                for l in self.filtered(lambda d: d.state == 'approved').labour_ids]
        self.env['construction.cost.ledger']._sync_source(self, 'actual', vals)

    @api.model
    def _cron_missing_reports(self):
        """Remind site engineers of running sites without yesterday's report."""
        day = fields.Date.context_today(self) - timedelta(days=1)
        sites = self.env['project.project'].search([('is_construction', '=', True), ('site_stage', 'in', ('mobilization', 'execution'))])
        done = self.search([('project_id', 'in', sites.ids), ('date', '=', day)]).project_id
        todo = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        for site in sites - done:
            summary = self.env._('Daily report missing for %s', day)
            if not site.activity_ids.filtered(lambda a: a.summary == summary):
                site.activity_schedule(activity_type_id=todo.id if todo else False, summary=summary,
                                       user_id=(site.site_engineer_id or site.user_id or self.env.user).id)


class ConstructionDprWork(models.Model):
    _name = 'construction.dpr.work'
    _description = 'Daily Report Work Line'

    dpr_id = fields.Many2one('construction.dpr', required=True, ondelete='cascade', index=True)
    work_order_line_id = fields.Many2one('construction.work.order.line', 'Work Order Item',
                                         domain="[('work_order_id.project_id', '=', parent.project_id), ('work_order_id.state', '=', 'running')]")
    boq_line_id = fields.Many2one('construction.boq.line', 'BOQ Item',
                                  domain="[('boq_id.project_id', '=', parent.project_id), ('display_type', '=', False), ('boq_id.state', '=', 'approved')]")
    name = fields.Char('Work Done', required=True)
    qty = fields.Float('Quantity')
    uom_id = fields.Many2one('uom.uom', 'Unit')

    @api.onchange('work_order_line_id')
    def _onchange_wo_line(self):
        if self.work_order_line_id:
            self.name = self.work_order_line_id.name
            self.uom_id = self.work_order_line_id.uom_id
            self.boq_line_id = self.work_order_line_id.boq_line_id

    @api.onchange('boq_line_id')
    def _onchange_boq_line(self):
        if self.boq_line_id and not self.name:
            self.name = self.boq_line_id.name
            self.uom_id = self.boq_line_id.uom_id


class ConstructionDprLabour(models.Model):
    _name = 'construction.dpr.labour'
    _description = 'Daily Report Labour'

    dpr_id = fields.Many2one('construction.dpr', required=True, ondelete='cascade', index=True)
    contractor_id = fields.Many2one('res.partner', 'Contractor')
    employee_id = fields.Many2one('hr.employee', 'Worker')
    trade = fields.Char('Trade', help='e.g. Mason, Steel fixer, Helper')
    count = fields.Integer('Workers', default=1)
    hours = fields.Float('Hours', default=8.0)
    daily_wage = fields.Monetary('Daily Wage')
    overtime_hours = fields.Float('Overtime (h)')
    overtime_rate = fields.Monetary('Overtime Rate / h')
    amount = fields.Monetary(compute='_compute_amount', store=True)
    currency_id = fields.Many2one(related='dpr_id.currency_id')
    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')

    @api.depends('count', 'daily_wage', 'hours', 'overtime_hours', 'overtime_rate')
    def _compute_amount(self):
        for l in self:
            l.amount = l.count * (l.daily_wage * min(l.hours, 8.0) / 8.0 + l.overtime_hours * l.overtime_rate)


class ConstructionBoqLineProgress(models.Model):
    _inherit = 'construction.boq.line'

    dpr_work_ids = fields.One2many('construction.dpr.work', 'boq_line_id')
    done_qty = fields.Float('Done Qty', compute='_compute_done_qty', store=True)
    progress = fields.Float('Progress (%)', compute='_compute_done_qty', store=True)

    @api.depends('dpr_work_ids.qty', 'dpr_work_ids.dpr_id.state', 'quantity')
    def _compute_done_qty(self):
        for l in self:
            l.done_qty = sum(l.dpr_work_ids.filtered(lambda d: d.dpr_id.state == 'approved').mapped('qty'))
            l.progress = min(100.0, 100.0 * l.done_qty / l.quantity) if l.quantity and not l.display_type else 0.0


class ConstructionBoqProgress(models.Model):
    _inherit = 'construction.boq'

    progress = fields.Float('Work Done (%)', compute='_compute_boq_progress', store=True)

    @api.depends('line_ids.progress', 'line_ids.total')
    def _compute_boq_progress(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: not l.display_type)
            total = sum(lines.mapped('total'))
            rec.progress = sum(l.total * l.progress for l in lines) / total if total else 0.0


class ConstructionPhaseBoq(models.Model):
    _inherit = 'construction.phase'

    progress_mode = fields.Selection(selection_add=[('boq', 'From BOQ Quantities')], ondelete={'boq': 'set default'})
    boq_ids = fields.One2many('construction.boq', 'phase_id')

    @api.depends('boq_ids.progress', 'boq_ids.state', 'boq_ids.total_cost')
    def _compute_progress(self):
        super()._compute_progress()
        for rec in self.filtered(lambda p: p.progress_mode == 'boq'):
            boqs = rec.boq_ids.filtered(lambda b: b.state == 'approved')
            total = sum(boqs.mapped('total_cost'))
            rec.progress = sum(b.total_cost * b.progress for b in boqs) / total if total else 0.0


class ProjectProjectDpr(models.Model):
    _inherit = 'project.project'

    dpr_count = fields.Integer(compute='_compute_dpr_counts')
    work_order_count = fields.Integer(compute='_compute_dpr_counts')

    def _compute_dpr_counts(self):
        dprs = dict(self.env['construction.dpr']._read_group([('project_id', 'in', self.ids)], ['project_id'], ['__count']))
        wos = dict(self.env['construction.work.order']._read_group([('project_id', 'in', self.ids)], ['project_id'], ['__count']))
        for rec in self:
            rec.dpr_count, rec.work_order_count = dprs.get(rec, 0), wos.get(rec, 0)

    def _open(self, model, name):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': name, 'res_model': model, 'view_mode': 'list,form',
                'domain': [('project_id', '=', self.id)], 'context': {'default_project_id': self.id}}

    def action_view_dprs(self):
        return self._open('construction.dpr', self.env._('Daily Reports'))

    def action_view_work_orders(self):
        return self._open('construction.work.order', self.env._('Work Orders'))
