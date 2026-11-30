from odoo import api, fields, models
from odoo.exceptions import UserError

SITE = {'domain': [('is_construction', '=', True)]}


class SeqMixin(models.AbstractModel):
    _name = 'construction.seq.mixin'
    _description = 'Construction numbered document'
    _seq_code = None

    name = fields.Char(default='/', copy=False, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code(self._seq_code) or '/'
        return super().create(vals_list)


class ConstructionChecklist(models.Model):
    _name = 'construction.checklist'
    _description = 'Inspection Checklist'

    name = fields.Char(required=True)
    line_ids = fields.One2many('construction.checklist.line', 'checklist_id', copy=True)


class ConstructionChecklistLine(models.Model):
    _name = 'construction.checklist.line'
    _description = 'Checklist Item'
    _order = 'sequence, id'

    checklist_id = fields.Many2one('construction.checklist', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    name = fields.Char('Check', required=True)


class ConstructionInspection(models.Model):
    _name = 'construction.inspection'
    _description = 'Quality Inspection'
    _inherit = ['construction.seq.mixin', 'mail.thread']
    _seq_code = 'construction.inspection'
    _order = 'date desc, id desc'

    project_id = fields.Many2one('project.project', 'Site', required=True, **SITE)
    phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', project_id)]")
    checklist_id = fields.Many2one('construction.checklist', 'Checklist')
    location = fields.Char()
    date = fields.Date(default=fields.Date.context_today, required=True)
    inspector_id = fields.Many2one('res.users', default=lambda s: s.env.user)
    line_ids = fields.One2many('construction.inspection.line', 'inspection_id')
    result = fields.Selection([('pass', 'Passed'), ('fail', 'Failed')], compute='_compute_result', store=True)
    snag_ids = fields.One2many('construction.snag', 'inspection_id')
    state = fields.Selection([('draft', 'Draft'), ('done', 'Done')], default='draft', tracking=True)

    @api.onchange('checklist_id')
    def _onchange_checklist(self):
        if self.checklist_id:
            self.line_ids = [(5, 0, 0)] + [(0, 0, {'name': l.name}) for l in self.checklist_id.line_ids]

    @api.depends('line_ids.result')
    def _compute_result(self):
        for rec in self:
            rec.result = 'fail' if 'fail' in rec.line_ids.mapped('result') else 'pass'

    def action_done(self):
        for rec in self.filtered(lambda r: r.state == 'draft'):
            if any(not l.result for l in rec.line_ids):
                raise UserError(self.env._('Give a result for every check first.'))
            self.env['construction.snag'].create([{
                'project_id': rec.project_id.id, 'inspection_id': rec.id, 'location': rec.location,
                'description': '%s%s' % (l.name, ' - %s' % l.remark if l.remark else '')}
                for l in rec.line_ids.filtered(lambda l: l.result == 'fail')])
            rec.state = 'done'


class ConstructionInspectionLine(models.Model):
    _name = 'construction.inspection.line'
    _description = 'Inspection Result'

    inspection_id = fields.Many2one('construction.inspection', required=True, ondelete='cascade')
    name = fields.Char('Check', required=True)
    result = fields.Selection([('pass', 'Pass'), ('fail', 'Fail'), ('na', 'N/A')])
    remark = fields.Char()


class ConstructionSnag(models.Model):
    _name = 'construction.snag'
    _description = 'Snag / Punch Item'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'priority desc, id desc'
    _rec_name = 'description'

    project_id = fields.Many2one('project.project', 'Site', required=True, **SITE)
    inspection_id = fields.Many2one('construction.inspection', index='btree_not_null')
    description = fields.Char(required=True)
    location = fields.Char()
    priority = fields.Selection([('0', 'Normal'), ('1', 'High')], default='0')
    responsible_id = fields.Many2one('res.users', 'Responsible')
    contractor_id = fields.Many2one('res.partner', 'Contractor')
    date_due = fields.Date('Fix By')
    photo_ids = fields.Many2many('ir.attachment', string='Photos')
    state = fields.Selection([('open', 'Open'), ('fixed', 'Fixed'), ('verified', 'Verified')], default='open', tracking=True)

    def action_fixed(self):
        self.write({'state': 'fixed'})

    def action_verify(self):
        if any(r.state != 'fixed' for r in self):
            raise UserError(self.env._('Only fixed items can be verified.'))
        self.write({'state': 'verified'})

    def action_reopen(self):
        self.write({'state': 'open'})


class ConstructionIncident(models.Model):
    _name = 'construction.incident'
    _description = 'HSE Incident'
    _inherit = ['construction.seq.mixin', 'mail.thread', 'mail.activity.mixin']
    _seq_code = 'construction.incident'
    _order = 'date desc, id desc'

    project_id = fields.Many2one('project.project', 'Site', required=True, **SITE)
    date = fields.Datetime(default=fields.Datetime.now, required=True)
    kind = fields.Selection([('near_miss', 'Near Miss'), ('first_aid', 'First Aid'), ('injury', 'Lost Time Injury'),
                             ('property', 'Property Damage'), ('environment', 'Environmental')], required=True, default='near_miss')
    severity = fields.Selection([('low', 'Low'), ('medium', 'Medium'), ('high', 'High')], default='low', required=True)
    people_injured = fields.Integer()
    lost_days = fields.Integer('Lost Days')
    description = fields.Text(required=True)
    root_cause = fields.Text()
    corrective_action = fields.Text()
    reported_by = fields.Many2one('res.users', default=lambda s: s.env.user)
    state = fields.Selection([('open', 'Reported'), ('investigation', 'Under Investigation'), ('closed', 'Closed')], default='open', tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        todo = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        for rec in recs.filtered(lambda r: r.severity == 'high' or r.kind == 'injury'):
            rec.activity_schedule(activity_type_id=todo.id if todo else False, summary=self.env._('Investigate %s', rec.name),
                                  user_id=(rec.project_id.user_id or self.env.user).id)
        return recs

    def action_investigate(self):
        self.write({'state': 'investigation'})

    def action_close(self):
        if any(not r.corrective_action for r in self):
            raise UserError(self.env._('Write the corrective action before closing.'))
        self.write({'state': 'closed'})


class ConstructionDrawing(models.Model):
    _name = 'construction.drawing'
    _description = 'Drawing / Document'
    _inherit = ['mail.thread']
    _order = 'number, revision desc'
    _rec_name = 'number'

    number = fields.Char('Drawing No.', required=True)
    title = fields.Char(required=True)
    project_id = fields.Many2one('project.project', 'Site', required=True, **SITE)
    discipline = fields.Selection([('arch', 'Architectural'), ('struct', 'Structural'), ('mep', 'MEP'), ('civil', 'Civil'),
                                   ('shop', 'Shop Drawing'), ('doc', 'Document')], default='arch', required=True)
    revision = fields.Char(default='0', required=True)
    date = fields.Date(default=fields.Date.context_today)
    file = fields.Binary(attachment=True)
    filename = fields.Char()
    status = fields.Selection([('ifc', 'For Construction'), ('review', 'For Review'), ('approved', 'Approved'),
                               ('superseded', 'Superseded')], default='review', tracking=True)
    previous_id = fields.Many2one('construction.drawing', 'Previous Revision', readonly=True)

    @api.depends('number', 'revision', 'title')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s Rev %s - %s' % (rec.number, rec.revision, rec.title)

    def action_new_revision(self):
        self.ensure_one()
        if self.status == 'superseded':
            raise UserError(self.env._('This revision is already superseded.'))
        rev = self.revision
        nxt = str(int(rev) + 1) if rev.isdigit() else (chr(ord(rev[-1]) + 1) if rev else 'A')
        new = self.copy({'revision': nxt, 'previous_id': self.id, 'status': 'review', 'file': False, 'filename': False})
        self.status = 'superseded'
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': new.id, 'view_mode': 'form'}


class ConstructionRfi(models.Model):
    _name = 'construction.rfi'
    _description = 'Request for Information'
    _inherit = ['construction.seq.mixin', 'mail.thread', 'mail.activity.mixin']
    _seq_code = 'construction.rfi'
    _order = 'id desc'

    project_id = fields.Many2one('project.project', 'Site', required=True, **SITE)
    subject = fields.Char(required=True)
    question = fields.Html(required=True)
    partner_id = fields.Many2one('res.partner', 'Addressed To')
    drawing_id = fields.Many2one('construction.drawing', 'Drawing', domain="[('project_id', '=', project_id)]")
    date = fields.Date(default=fields.Date.context_today)
    date_due = fields.Date('Reply By')
    answer = fields.Html()
    answer_date = fields.Date(readonly=True)
    overdue = fields.Boolean(compute='_compute_overdue', search='_search_overdue')
    state = fields.Selection([('open', 'Open'), ('answered', 'Answered'), ('closed', 'Closed')], default='open', tracking=True)

    @api.onchange('project_id')
    def _onchange_project(self):
        self.partner_id = self.project_id.consultant_id or self.partner_id

    def _compute_overdue(self):
        today = fields.Date.context_today(self)
        for rec in self:
            rec.overdue = rec.state == 'open' and bool(rec.date_due) and rec.date_due < today

    def _search_overdue(self, operator, value):
        dom = [('state', '=', 'open'), ('date_due', '<', fields.Date.context_today(self))]
        if operator in ('in', 'not in'):
            positive = (True in value) == (operator == 'in')
        else:
            positive = (operator == '=') == bool(value)
        return dom if positive else ['!', '&'] + dom

    def action_answer(self):
        if any(not r.answer for r in self):
            raise UserError(self.env._('Write the answer first.'))
        self.write({'state': 'answered', 'answer_date': fields.Date.context_today(self)})

    def action_close(self):
        self.write({'state': 'closed'})


class ConstructionVariation(models.Model):
    _name = 'construction.variation'
    _description = 'Variation Order'
    _inherit = ['construction.seq.mixin', 'mail.thread', 'mail.activity.mixin']
    _seq_code = 'construction.variation'
    _order = 'id desc'

    project_id = fields.Many2one('project.project', 'Site', required=True, **SITE)
    title = fields.Char(required=True)
    reason = fields.Selection([('client', 'Client Request'), ('design', 'Design Change'), ('site', 'Site Condition'),
                               ('other', 'Other')], default='client')
    description = fields.Html()
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    line_ids = fields.One2many('construction.variation.line', 'variation_id', copy=True)
    amount = fields.Monetary('Contract Change', compute='_compute_amount', store=True)
    cost_impact = fields.Monetary('Expected Cost')
    days_impact = fields.Integer('Time Extension (days)')
    approved_by_client = fields.Char('Approved By (client)', readonly=True)
    approved_date = fields.Date(readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('submitted', 'Sent to Client'), ('approved', 'Approved'), ('rejected', 'Rejected')],
                             default='draft', tracking=True)

    @api.depends('line_ids.amount')
    def _compute_amount(self):
        for rec in self:
            rec.amount = sum(rec.line_ids.mapped('amount'))

    def action_submit(self):
        if any(r.state != 'draft' or not r.line_ids for r in self):
            raise UserError(self.env._('Add the variation items to a draft order first.'))
        self.write({'state': 'submitted'})

    def action_approve(self, approver=None):
        for rec in self:
            if rec.state != 'submitted':
                raise UserError(self.env._('Only orders sent to the client can be approved.'))
            rec.write({'state': 'approved', 'approved_date': fields.Date.context_today(self),
                       'approved_by_client': approver or rec.project_id.partner_id.name or self.env.user.name})
            rec.project_id.contract_value += rec.amount
            rec.project_id.message_post(body=self.env._('Variation %(v)s approved: contract value %(a)s, %(d)s extra days.',
                                                        v=rec.name, a=rec.amount, d=rec.days_impact))

    def action_reject(self):
        self.filtered(lambda r: r.state == 'submitted').write({'state': 'rejected'})


class ConstructionVariationLine(models.Model):
    _name = 'construction.variation.line'
    _description = 'Variation Item'

    variation_id = fields.Many2one('construction.variation', required=True, ondelete='cascade')
    name = fields.Char(required=True)
    uom_id = fields.Many2one('uom.uom', 'Unit')
    quantity = fields.Float(default=1.0)
    rate = fields.Monetary()
    amount = fields.Monetary(compute='_compute_amount', store=True)
    currency_id = fields.Many2one(related='variation_id.currency_id')

    @api.depends('quantity', 'rate')
    def _compute_amount(self):
        for l in self:
            l.amount = l.quantity * l.rate


class ProjectProjectQuality(models.Model):
    _inherit = 'project.project'

    open_snag_count = fields.Integer(compute='_compute_quality_counts')
    open_rfi_count = fields.Integer(compute='_compute_quality_counts')
    incident_count = fields.Integer(compute='_compute_quality_counts')
    variation_amount = fields.Monetary('Approved Variations', compute='_compute_quality_counts')

    def _compute_quality_counts(self):
        def count(model, dom):
            return dict(self.env[model]._read_group([('project_id', 'in', self.ids)] + dom, ['project_id'], ['__count']))
        snags, rfis = count('construction.snag', [('state', '!=', 'verified')]), count('construction.rfi', [('state', '=', 'open')])
        incidents = count('construction.incident', [])
        vos = dict(self.env['construction.variation']._read_group([('project_id', 'in', self.ids), ('state', '=', 'approved')],
                                                                  ['project_id'], ['amount:sum']))
        for rec in self:
            rec.open_snag_count, rec.open_rfi_count = snags.get(rec, 0), rfis.get(rec, 0)
            rec.incident_count, rec.variation_amount = incidents.get(rec, 0), vos.get(rec, 0.0)

    def action_view_snags(self):
        return self._open('construction.snag', self.env._('Snags'))

    def action_view_rfis(self):
        return self._open('construction.rfi', self.env._('RFIs'))

    def action_view_incidents(self):
        return self._open('construction.incident', self.env._('HSE Incidents'))
