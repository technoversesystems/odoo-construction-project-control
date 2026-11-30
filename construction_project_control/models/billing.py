from odoo import api, fields, models, _
from odoo.exceptions import UserError


class ResCompanyBilling(models.Model):
    _inherit = 'res.company'

    construction_retention_receivable_id = fields.Many2one('account.account', 'Retention Receivable (clients)')
    construction_retention_payable_id = fields.Many2one('account.account', 'Retention Payable (subcontractors)')
    construction_advance_account_id = fields.Many2one('account.account', 'Advance Account')
    construction_wht_account_id = fields.Many2one('account.account', 'Tax Withheld Account')


class ConstructionSubcontract(models.Model):
    _name = 'construction.subcontract'
    _description = 'Subcontract'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(default='/', copy=False, readonly=True)
    title = fields.Char(required=True)
    project_id = fields.Many2one('project.project', 'Site', required=True, tracking=True, domain=[('is_construction', '=', True)])
    phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', project_id)]")
    partner_id = fields.Many2one('res.partner', 'Subcontractor', required=True, tracking=True)
    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(default=fields.Date.context_today)
    retention_percent = fields.Float('Retention (%)', default=5.0)
    tax_withheld_percent = fields.Float('Tax Withheld (%)')
    advance_amount = fields.Monetary('Advance Paid')
    advance_recovery_percent = fields.Float('Advance Recovery (% of each bill)', default=10.0)
    line_ids = fields.One2many('construction.subcontract.line', 'subcontract_id', 'Scope', copy=True)
    bill_ids = fields.One2many('construction.ra.bill', 'subcontract_id')
    amount = fields.Monetary('Contract Value', compute='_compute_amounts', store=True)
    billed_amount = fields.Monetary('Certified', compute='_compute_amounts')
    retention_held = fields.Monetary(compute='_compute_amounts')
    advance_recovered = fields.Monetary(compute='_compute_amounts')
    retention_released = fields.Boolean(copy=False, readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('running', 'Running'), ('closed', 'Closed'), ('cancel', 'Cancelled')],
                             default='draft', tracking=True)
    terms = fields.Html()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('construction.subcontract') or '/'
        return super().create(vals_list)

    @api.depends('line_ids.amount', 'bill_ids.state', 'bill_ids.gross_amount')
    def _compute_amounts(self):
        for rec in self:
            bills = rec.bill_ids.filtered(lambda b: b.state == 'approved')
            rec.amount = sum(rec.line_ids.mapped('amount'))
            rec.billed_amount = sum(bills.mapped('gross_amount'))
            rec.retention_held = sum(bills.mapped('retention_amount'))
            rec.advance_recovered = sum(bills.mapped('advance_amount'))

    def action_start(self):
        self.write({'state': 'running'})

    def action_cancel(self):
        if self.bill_ids.filtered(lambda b: b.state == 'approved'):
            raise UserError(_('A subcontract with approved bills cannot be cancelled.'))
        self.write({'state': 'cancel'})

    def action_new_bill(self):
        self.ensure_one()
        if self.state != 'running':
            raise UserError(_('Start the subcontract first.'))
        bill = self.env['construction.ra.bill'].create({
            'bill_type': 'subcontract', 'subcontract_id': self.id, 'project_id': self.project_id.id, 'partner_id': self.partner_id.id,
            'line_ids': [(0, 0, {'scope_line_id': l.id, 'name': l.name, 'uom_id': l.uom_id.id, 'rate': l.rate, 'qty': 0}) for l in self.line_ids]})
        return {'type': 'ir.actions.act_window', 'res_model': bill._name, 'res_id': bill.id, 'view_mode': 'form'}

    def action_release_retention(self):
        self.ensure_one()
        if not self.retention_held or self.retention_released:
            raise UserError(_('There is no retention to release.'))
        account = self.company_id.construction_retention_payable_id
        if not account:
            raise UserError(_('Set the retention payable account in the company Construction settings.'))
        move = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.partner_id.id, 'ref': _('Retention release %s', self.name),
            'invoice_line_ids': [(0, 0, {'name': _('Retention release %s', self.name), 'quantity': 1,
                                         'price_unit': self.retention_held, 'account_id': account.id, 'tax_ids': [(6, 0, [])]})]})
        self.retention_released = True
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'res_id': move.id, 'view_mode': 'form'}


class ConstructionSubcontractLine(models.Model):
    _name = 'construction.subcontract.line'
    _description = 'Subcontract Scope Item'

    subcontract_id = fields.Many2one('construction.subcontract', required=True, ondelete='cascade', index=True)
    boq_line_id = fields.Many2one('construction.boq.line', 'BOQ Item')
    name = fields.Char(required=True)
    uom_id = fields.Many2one('uom.uom', 'Unit')
    quantity = fields.Float(default=1.0)
    rate = fields.Monetary()
    amount = fields.Monetary(compute='_compute_amount', store=True)
    currency_id = fields.Many2one(related='subcontract_id.currency_id')

    @api.depends('quantity', 'rate')
    def _compute_amount(self):
        for l in self:
            l.amount = l.quantity * l.rate

    @api.onchange('boq_line_id')
    def _onchange_boq_line(self):
        if self.boq_line_id:
            self.name, self.uom_id, self.quantity = self.boq_line_id.name, self.boq_line_id.uom_id, self.boq_line_id.quantity


class ConstructionRaBill(models.Model):
    _name = 'construction.ra.bill'
    _description = 'Running Account Bill'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'

    name = fields.Char(default='/', copy=False, readonly=True)
    bill_type = fields.Selection([('client', 'Client Bill'), ('subcontract', 'Subcontractor Bill')], required=True, default='client')
    project_id = fields.Many2one('project.project', 'Site', required=True, domain=[('is_construction', '=', True)])
    partner_id = fields.Many2one('res.partner', required=True)
    subcontract_id = fields.Many2one('construction.subcontract', index=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(default=fields.Date.context_today, required=True)
    period_from = fields.Date()
    period_to = fields.Date()
    is_final = fields.Boolean('Final Bill')
    line_ids = fields.One2many('construction.ra.bill.line', 'bill_id', 'Measurements')
    gross_amount = fields.Monetary('Work Done (this bill)', compute='_compute_totals', store=True)
    retention_percent = fields.Float('Retention (%)')
    retention_amount = fields.Monetary(compute='_compute_totals', store=True)
    advance_amount = fields.Monetary('Advance Recovery', compute='_compute_totals', store=True, readonly=False)
    tax_withheld_percent = fields.Float('Tax Withheld (%)')
    tax_withheld_amount = fields.Monetary('Tax Withheld', compute='_compute_totals', store=True)
    other_deduction = fields.Monetary('Other Deductions')
    net_amount = fields.Monetary('Net Payable', compute='_compute_totals', store=True)
    move_id = fields.Many2one('account.move', 'Invoice / Bill', copy=False, readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('cancel', 'Cancelled')],
                             default='draft', tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('subcontract_id'):
                sc = self.env['construction.subcontract'].browse(vals['subcontract_id'])
                vals.setdefault('retention_percent', sc.retention_percent)
                vals.setdefault('tax_withheld_percent', sc.tax_withheld_percent)
            elif vals.get('project_id'):
                vals.setdefault('retention_percent', self.env['project.project'].browse(vals['project_id']).retention_percent)
            if vals.get('name', '/') == '/':
                code = 'construction.ra.bill.sub' if vals.get('bill_type') == 'subcontract' else 'construction.ra.bill'
                vals['name'] = self.env['ir.sequence'].next_by_code(code) or '/'
        return super().create(vals_list)

    @api.depends('line_ids.amount', 'retention_percent', 'tax_withheld_percent', 'other_deduction', 'subcontract_id')
    def _compute_totals(self):
        for rec in self:
            gross = sum(rec.line_ids.mapped('amount'))
            rec.gross_amount = gross
            rec.retention_amount = gross * rec.retention_percent / 100.0
            sc = rec.subcontract_id
            if sc and sc.advance_amount:
                left = sc.advance_amount - sum(sc.bill_ids.filtered(lambda b: b.state == 'approved' and b != rec).mapped('advance_amount'))
                rec.advance_amount = max(0.0, min(left, gross * sc.advance_recovery_percent / 100.0))
            rec.tax_withheld_amount = gross * rec.tax_withheld_percent / 100.0
            rec.net_amount = gross - rec.retention_amount - rec.advance_amount - rec.tax_withheld_amount - rec.other_deduction

    def action_load_boq(self):
        """Client bill: one measurement line per approved BOQ item, at the tender rate."""
        self.ensure_one()
        boqs = self.env['construction.boq'].search([('project_id', '=', self.project_id.id), ('state', '=', 'approved')])
        known = self.line_ids.boq_line_id
        self.write({'line_ids': [(0, 0, {'boq_line_id': l.id, 'name': l.name, 'uom_id': l.uom_id.id, 'qty': 0,
                                         'rate': l.unit_rate * (1 + l.boq_id.markup_percent / 100.0)})
                                 for l in boqs.line_ids if not l.display_type and l not in known]})

    def action_submit(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('Only draft bills can be submitted.'))
            for l in rec.line_ids:
                if l.contract_qty and l.cumulative_qty > l.contract_qty + 1e-6:
                    raise UserError(_('%(i)s: total billed %(c)s is more than the contract quantity %(q)s.',
                                               i=l.name, c=l.cumulative_qty, q=l.contract_qty))
            if not rec.gross_amount:
                raise UserError(_('Enter the work done in this bill first.'))
        self.write({'state': 'submitted'})

    def _account(self, field, label):
        account = self.company_id[field]
        if not account:
            raise UserError(_('Set the %s in the company Construction settings.', label))
        return account

    def action_approve(self):
        for rec in self:
            if rec.state != 'submitted':
                raise UserError(_('Only submitted bills can be approved.'))
            rec.state = 'approved'
            rec.move_id = rec._create_move()
            if rec.is_final and rec.subcontract_id:
                rec.subcontract_id.state = 'closed'

    def _create_move(self):
        self.ensure_one()
        client = self.bill_type == 'client'
        sc = self.subcontract_id
        work = {'name': _('Work done %(b)s (%(p)s)', b=self.name, p=self.project_id.display_name), 'quantity': 1,
                'price_unit': self.gross_amount}
        if not client:
            work.update(construction_project_id=self.project_id.id, construction_phase_id=sc.phase_id.id, cost_code_id=sc.cost_code_id.id)
        lines = [work]
        deductions = [
            (self.retention_amount, 'construction_retention_receivable_id' if client else 'construction_retention_payable_id',
             _('Retention')),
            (self.advance_amount, 'construction_advance_account_id', _('Advance recovery')),
            (self.tax_withheld_amount, 'construction_wht_account_id', _('Tax withheld')),
        ]
        for amount, field, label in deductions:
            if amount:
                lines.append({'name': label, 'quantity': 1, 'price_unit': -amount,
                              'account_id': self._account(field, self._fields_label(field)).id})
        if self.other_deduction:
            lines.append({'name': _('Other deductions'), 'quantity': 1, 'price_unit': -self.other_deduction})
        return self.env['account.move'].create({
            'move_type': 'out_invoice' if client else 'in_invoice', 'partner_id': self.partner_id.id, 'invoice_date': self.date,
            'ref': self.name, 'invoice_line_ids': [(0, 0, dict(l, tax_ids=[(6, 0, [])])) for l in lines]})

    def _fields_label(self, field):
        return self.env['res.company']._fields[field].string

    def action_cancel(self):
        for rec in self:
            if rec.move_id and rec.move_id.state == 'posted':
                raise UserError(_('Reset or cancel the posted invoice first.'))
            rec.move_id.unlink()
        self.write({'state': 'cancel'})

    def action_draft(self):
        self.filtered(lambda r: r.state in ('submitted', 'cancel')).write({'state': 'draft'})


class ConstructionRaBillLine(models.Model):
    _name = 'construction.ra.bill.line'
    _description = 'Measurement Book Line'

    bill_id = fields.Many2one('construction.ra.bill', required=True, ondelete='cascade', index=True)
    boq_line_id = fields.Many2one('construction.boq.line', 'BOQ Item')
    scope_line_id = fields.Many2one('construction.subcontract.line', 'Scope Item')
    name = fields.Char(required=True)
    uom_id = fields.Many2one('uom.uom', 'Unit')
    nos = fields.Float('Nos')
    length = fields.Float()
    breadth = fields.Float()
    height = fields.Float()
    qty = fields.Float('Quantity (this bill)')
    current_qty = fields.Float('This Bill', compute='_compute_qty', store=True)
    previous_qty = fields.Float('Previous', compute='_compute_previous')
    cumulative_qty = fields.Float('Up to Date', compute='_compute_previous')
    contract_qty = fields.Float('Contract Qty', compute='_compute_previous')
    rate = fields.Monetary()
    amount = fields.Monetary(compute='_compute_qty', store=True)
    currency_id = fields.Many2one(related='bill_id.currency_id')

    @api.depends('nos', 'length', 'breadth', 'height', 'qty', 'rate')
    def _compute_qty(self):
        for l in self:
            if l.nos:
                l.current_qty = l.nos * (l.length or 1.0) * (l.breadth or 1.0) * (l.height or 1.0)
            else:
                l.current_qty = l.qty
            l.amount = l.current_qty * l.rate

    def _compute_previous(self):
        for l in self:
            bill = l.bill_id
            dom = [('bill_id.state', '=', 'approved'), ('bill_id', '!=', bill._origin.id or 0)]
            if l.scope_line_id:
                dom += [('scope_line_id', '=', l.scope_line_id.id)]
                l.contract_qty = l.scope_line_id.quantity
            elif l.boq_line_id:
                dom += [('boq_line_id', '=', l.boq_line_id.id), ('bill_id.bill_type', '=', bill.bill_type)]
                l.contract_qty = l.boq_line_id.quantity
            else:
                l.contract_qty = 0.0
                l.previous_qty, l.cumulative_qty = 0.0, l.current_qty
                continue
            if bill._origin.id and bill.state == 'approved':
                dom += [('bill_id.date', '<=', bill.date), ('bill_id.id', '<', bill._origin.id)]
            l.previous_qty = sum(self.search(dom).mapped('current_qty'))
            l.cumulative_qty = l.previous_qty + l.current_qty


class ProjectProjectBilling(models.Model):
    _inherit = 'project.project'

    retention_percent = fields.Float('Client Retention (%)', default=5.0)
    subcontract_count = fields.Integer(compute='_compute_billing_counts')
    ra_bill_count = fields.Integer(compute='_compute_billing_counts')
    billed_to_client = fields.Monetary('Billed to Client', compute='_compute_billing_counts')

    def _compute_billing_counts(self):
        subs = dict(self.env['construction.subcontract']._read_group17([('project_id', 'in', self.ids)], ['project_id'], ['__count']))
        bills = self.env['construction.ra.bill'].search([('project_id', 'in', self.ids), ('bill_type', '=', 'client')])
        for rec in self:
            mine = bills.filtered(lambda b: b.project_id == rec)
            rec.subcontract_count, rec.ra_bill_count = subs.get(rec, 0), len(mine)
            rec.billed_to_client = sum(mine.filtered(lambda b: b.state == 'approved').mapped('gross_amount'))

    def action_view_subcontracts(self):
        return self._open('construction.subcontract', _('Subcontracts'))

    def action_view_ra_bills(self):
        action = self._open('construction.ra.bill', _('Client RA Bills'))
        action['domain'] += [('bill_type', '=', 'client')]
        action['context'].update(default_bill_type='client', default_partner_id=self.partner_id.id)
        return action
