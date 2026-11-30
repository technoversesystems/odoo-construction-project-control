from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class ProjectProject(models.Model):
    _name = 'project.project'
    _inherit = ['project.project', 'mail.activity.mixin']
    _sql_constraints = [
        ('site_code_uniq', 'unique(site_code, company_id)', 'The site code must be unique.'),
    ]

    is_construction = fields.Boolean('Construction Site')
    site_code = fields.Char('Site Code', copy=False, index=True)
    site_engineer_id = fields.Many2one('res.users', 'Site Engineer')
    consultant_id = fields.Many2one('res.partner', 'Consultant')
    contract_value = fields.Monetary('Contract Value', tracking=True)
    contract_ref = fields.Char('Contract / Tender Ref')
    site_address = fields.Char('Site Address')
    latitude = fields.Float(digits=(10, 7))
    longitude = fields.Float(digits=(10, 7))
    map_url = fields.Char('Map', compute='_compute_map_url')
    site_stage = fields.Selection([('tender', 'Tender'), ('mobilization', 'Mobilization'), ('execution', 'Execution'),
                                   ('handover', 'Handover'), ('closed', 'Closed'), ('hold', 'On Hold')],
                                  'Site Stage', default='tender', tracking=True)
    phase_ids = fields.One2many('construction.phase', 'project_id', 'Phases')
    phase_count = fields.Integer(compute='_compute_progress', store=True)
    site_progress = fields.Float('Progress (%)', compute='_compute_progress', store=True, group_operator='avg')


    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('is_construction') and not vals.get('site_code'):
                vals['site_code'] = self.env['ir.sequence'].next_by_code('construction.site')
        return super().create(vals_list)

    def write(self, vals):
        res = super().write(vals)
        if vals.get('is_construction'):
            for rec in self.filtered(lambda p: not p.site_code):
                rec.site_code = self.env['ir.sequence'].next_by_code('construction.site')
        return res

    @api.depends('latitude', 'longitude', 'site_address')
    def _compute_map_url(self):
        for rec in self:
            q = '%s,%s' % (('%.7f' % rec.latitude).rstrip('0').rstrip('.'), ('%.7f' % rec.longitude).rstrip('0').rstrip('.')) if rec.latitude or rec.longitude else (rec.site_address or '')
            rec.map_url = 'https://www.google.com/maps/search/?api=1&query=%s' % q.replace(' ', '+') if q else False

    @api.depends('phase_ids.progress', 'phase_ids.weight')
    def _compute_progress(self):
        for rec in self:
            phases = rec.phase_ids
            rec.phase_count = len(phases)
            total = sum(phases.mapped('weight'))
            rec.site_progress = sum(p.progress * p.weight for p in phases) / total if total else 0.0

    def action_view_phases(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Phases'), 'res_model': 'construction.phase',
                'view_mode': 'tree,form', 'domain': [('project_id', '=', self.id)],
                'context': {'default_project_id': self.id}}


class ConstructionPhase(models.Model):
    _name = 'construction.phase'
    _description = 'Construction Phase / WBS'
    _order = 'project_id, sequence, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    project_id = fields.Many2one('project.project', 'Site', required=True, ondelete='cascade', index=True,
                                 domain=[('is_construction', '=', True)])
    company_id = fields.Many2one('res.company', default=lambda s: s.env.company)
    date_start = fields.Date('Planned Start')
    date_end = fields.Date('Planned Finish')
    weight = fields.Float(default=1.0, help='Share of this phase in the site progress.')
    progress_mode = fields.Selection([('tasks', 'From Tasks'), ('manual', 'Manual')], default='tasks', required=True)
    manual_progress = fields.Float('Manual Progress (%)')
    progress = fields.Float('Progress (%)', compute='_compute_progress', store=True)
    task_ids = fields.One2many('project.task', 'phase_id', 'Tasks')
    task_count = fields.Integer(compute='_compute_progress', store=True)
    state = fields.Selection([('planned', 'Planned'), ('running', 'Running'), ('done', 'Done'), ('hold', 'On Hold')],
                             default='planned')
    responsible_id = fields.Many2one('res.users', 'Responsible')

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for rec in self:
            if rec.date_start and rec.date_end and rec.date_end < rec.date_start:
                raise ValidationError(_('The finish date of phase %s is before its start date.', rec.name))

    @api.constrains('manual_progress', 'weight')
    def _check_values(self):
        for rec in self:
            if not 0 <= rec.manual_progress <= 100 or rec.weight < 0:
                raise ValidationError(_('Progress must be between 0 and 100 and the weight cannot be negative.'))

    @api.model
    def _task_done(self, task):
        return task.stage_id.fold

    @api.depends('progress_mode', 'manual_progress', 'task_ids.stage_id.fold')
    def _compute_progress(self):
        for rec in self:
            tasks = rec.task_ids
            rec.task_count = len(tasks)
            if rec.progress_mode == 'manual' or not tasks:
                rec.progress = rec.manual_progress
            else:
                rec.progress = 100.0 * len(tasks.filtered(rec._task_done)) / len(tasks)

    def action_view_tasks(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.name, 'res_model': 'project.task',
                'view_mode': 'tree,form', 'domain': [('phase_id', '=', self.id)],
                'context': {'default_phase_id': self.id, 'default_project_id': self.project_id.id}}


class ProjectTask(models.Model):
    _inherit = 'project.task'

    phase_id = fields.Many2one('construction.phase', 'Phase', index=True, domain="[('project_id', '=', project_id)]")
