import base64
import csv
import io

from odoo import api, fields, models
from odoo.exceptions import UserError

COMPONENTS = ['material', 'labour', 'equipment', 'subcontract', 'overhead']
COLUMNS = ['Item', 'Description', 'Cost Code', 'Unit', 'Quantity', 'Material Rate', 'Labour Rate', 'Equipment Rate',
           'Subcontract Rate', 'Overhead Rate']


class ConstructionCostLedger(models.Model):
    _name = 'construction.cost.ledger'
    _description = 'Construction Cost Ledger'
    _order = 'date desc, id desc'

    project_id = fields.Many2one('project.project', 'Site', required=True, ondelete='cascade', index=True)
    phase_id = fields.Many2one('construction.phase', 'Phase', index=True)
    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code', index=True)
    date = fields.Date(required=True, default=fields.Date.context_today)
    entry_type = fields.Selection([('budget', 'Budget'), ('committed', 'Committed'), ('actual', 'Actual')],
                                  'Type', required=True, index=True)
    cost_type = fields.Selection([(c, c.title()) for c in COMPONENTS], 'Cost Type')
    name = fields.Char('Description')
    amount = fields.Monetary(required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    res_model = fields.Char('Source Model', index=True)
    res_id = fields.Integer('Source ID', index=True)
    boq_id = fields.Many2one('construction.boq', 'BOQ', index=True, ondelete='cascade')


class ConstructionBoq(models.Model):
    _name = 'construction.boq'
    _description = 'Bill of Quantities'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char('Reference', required=True, copy=False, readonly=True, default='/')
    title = fields.Char(required=True)
    project_id = fields.Many2one('project.project', 'Site', required=True, index=True, tracking=True,
                                 domain=[('is_construction', '=', True)])
    phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', project_id)]")
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(default=fields.Date.context_today, required=True)
    revision = fields.Integer(default=0, copy=False, readonly=True)
    previous_id = fields.Many2one('construction.boq', 'Previous Revision', copy=False, readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('review', 'Under Review'), ('approved', 'Approved'),
                              ('superseded', 'Superseded'), ('cancel', 'Cancelled')],
                             default='draft', tracking=True, copy=False)
    line_ids = fields.One2many('construction.boq.line', 'boq_id', 'Lines', copy=True)
    markup_percent = fields.Float('Margin (%)', default=10.0)
    approved_by = fields.Many2one('res.users', readonly=True, copy=False)
    approved_date = fields.Date(readonly=True, copy=False)
    note = fields.Html()
    total_material = fields.Monetary(compute='_compute_totals', store=True)
    total_labour = fields.Monetary(compute='_compute_totals', store=True)
    total_equipment = fields.Monetary(compute='_compute_totals', store=True)
    total_subcontract = fields.Monetary(compute='_compute_totals', store=True)
    total_overhead = fields.Monetary(compute='_compute_totals', store=True)
    total_cost = fields.Monetary('Estimated Cost', compute='_compute_totals', store=True, tracking=True)
    margin_amount = fields.Monetary('Margin', compute='_compute_totals', store=True)
    tender_price = fields.Monetary('Tender Price', compute='_compute_totals', store=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('construction.boq') or '/'
        return super().create(vals_list)

    @api.depends('line_ids.total', 'line_ids.material_amount', 'line_ids.labour_amount', 'line_ids.equipment_amount',
                 'line_ids.subcontract_amount', 'line_ids.overhead_amount', 'markup_percent')
    def _compute_totals(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: not l.display_type)
            for c in COMPONENTS:
                rec['total_' + c] = sum(lines.mapped(c + '_amount'))
            rec.total_cost = sum(lines.mapped('total'))
            rec.margin_amount = rec.total_cost * rec.markup_percent / 100.0
            rec.tender_price = rec.total_cost + rec.margin_amount

    # ------------------------------------------------------------------ workflow
    def _check_state(self, states):
        for rec in self:
            if rec.state not in states:
                raise UserError(self.env._('This action is not possible on BOQ %(n)s in status %(s)s.', n=rec.name,
                                           s=dict(rec._fields['state'].selection)[rec.state]))

    def action_submit(self):
        self._check_state(['draft'])
        if any(not r.line_ids.filtered(lambda l: not l.display_type) for r in self):
            raise UserError(self.env._('Add at least one BOQ item first.'))
        self.write({'state': 'review'})

    def action_draft(self):
        self._check_state(['review', 'cancel'])
        self.write({'state': 'draft'})

    def action_cancel(self):
        self._check_state(['draft', 'review'])
        self.write({'state': 'cancel'})

    def action_approve(self):
        self._check_state(['review'])
        for rec in self:
            # one approved BOQ per site and phase: the older one is superseded and its budget removed
            old = self.search([('project_id', '=', rec.project_id.id), ('phase_id', '=', rec.phase_id.id),
                               ('state', '=', 'approved'), ('id', '!=', rec.id)])
            old.write({'state': 'superseded'})
            self.env['construction.cost.ledger'].search([('boq_id', 'in', old.ids), ('entry_type', '=', 'budget')]).unlink()
            rec.write({'state': 'approved', 'approved_by': self.env.uid, 'approved_date': fields.Date.context_today(self)})
            rec._create_budget()

    def _create_budget(self):
        self.ensure_one()
        vals = {}
        for line in self.line_ids.filtered(lambda l: not l.display_type):
            for c in COMPONENTS:
                amount = line[c + '_amount']
                if amount:
                    key = (line.cost_code_id.id, c)
                    vals[key] = vals.get(key, 0.0) + amount
        self.env['construction.cost.ledger'].create([{
            'project_id': self.project_id.id, 'phase_id': self.phase_id.id, 'cost_code_id': code, 'company_id': self.company_id.id, 'cost_type': c,
            'date': self.date, 'entry_type': 'budget', 'amount': amount, 'name': self.name, 'boq_id': self.id,
            'res_model': self._name, 'res_id': self.id} for (code, c), amount in vals.items()])

    def action_revise(self):
        self.ensure_one()
        self._check_state(['approved'])
        new = self.copy({'revision': self.revision + 1, 'previous_id': self.id,
                         'name': '%s-R%s' % (self.name.split('-R')[0], self.revision + 1)})
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': new.id, 'view_mode': 'form'}

    # ------------------------------------------------------------------ excel
    def _rows(self):
        self.ensure_one()
        rows = []
        for l in self.line_ids:
            if l.display_type:
                rows.append([l.item_no or '', l.name, '', '', '', '', '', '', '', ''])
            else:
                rows.append([l.item_no or '', l.name, l.cost_code_id.code or '', l.uom_id.name or '', l.quantity,
                             l.material_rate, l.labour_rate, l.equipment_rate, l.subcontract_rate, l.overhead_rate])
        return rows

    def action_export_xlsx(self):
        self.ensure_one()
        import xlsxwriter
        buf = io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {'in_memory': True})
        ws = wb.add_worksheet('BOQ')
        bold = wb.add_format({'bold': True, 'bg_color': '#DDEBF7', 'border': 1})
        money = wb.add_format({'num_format': '#,##0.00'})
        ws.write_row(0, 0, COLUMNS + ['Unit Rate', 'Amount'], bold)
        for r, row in enumerate(self._rows(), 1):
            ws.write_row(r, 0, row)
            if row[4] != '':
                ws.write_formula(r, 10, '=SUM(F%d:J%d)' % (r + 1, r + 1), money)
                ws.write_formula(r, 11, '=E%d*K%d' % (r + 1, r + 1), money)
        ws.set_column(0, 0, 8)
        ws.set_column(1, 1, 45)
        ws.set_column(2, 11, 14)
        wb.close()
        att = self.env['ir.attachment'].create({'name': '%s.xlsx' % self.name.replace('/', '-'), 'res_model': self._name,
                                                'res_id': self.id, 'raw': buf.getvalue()})
        return {'type': 'ir.actions.act_url', 'url': '/web/content/%s?download=true' % att.id, 'target': 'self'}

    def import_rows(self, rows):
        """Add lines from rows in the export column order; rows without quantity become sections."""
        self.ensure_one()
        self._check_state(['draft'])
        Code, Uom = self.env['construction.cost.code'], self.env['uom.uom']
        seq = max(self.line_ids.mapped('sequence') or [0])
        vals = []

        def num(v):
            try:
                return float(str(v).replace(',', '')) if v not in (None, '') else 0.0
            except ValueError:
                return 0.0
        for row in rows:
            row = list(row) + [''] * (10 - len(row))
            if not str(row[1] or '').strip():
                continue
            seq += 1
            if row[4] in (None, ''):
                vals.append({'boq_id': self.id, 'sequence': seq, 'display_type': 'line_section',
                             'item_no': str(row[0] or ''), 'name': str(row[1])})
                continue
            code = Code.search([('code', '=', str(row[2]).strip())], limit=1) if row[2] else Code
            uom = Uom.search([('name', '=ilike', str(row[3]).strip())], limit=1) if row[3] else Uom
            vals.append({'boq_id': self.id, 'sequence': seq, 'item_no': str(row[0] or ''), 'name': str(row[1]),
                         'cost_code_id': code.id, 'uom_id': uom.id, 'quantity': num(row[4]),
                         **{c + '_rate': num(row[5 + i]) for i, c in enumerate(COMPONENTS)}})
        return self.env['construction.boq.line'].create(vals)


class ConstructionBoqLine(models.Model):
    _name = 'construction.boq.line'
    _description = 'BOQ Item'
    _order = 'boq_id, sequence, id'

    boq_id = fields.Many2one('construction.boq', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    display_type = fields.Selection([('line_section', 'Section'), ('line_note', 'Note')])
    item_no = fields.Char('Item')
    name = fields.Char('Description', required=True)
    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')
    product_id = fields.Many2one('product.product', 'Product')
    uom_id = fields.Many2one('uom.uom', 'Unit')
    quantity = fields.Float(default=1.0, digits='Product Unit of Measure')
    currency_id = fields.Many2one(related='boq_id.currency_id')
    material_rate = fields.Monetary('Material')
    labour_rate = fields.Monetary('Labour')
    equipment_rate = fields.Monetary('Equipment')
    subcontract_rate = fields.Monetary('Subcontract')
    overhead_rate = fields.Monetary('Overhead')
    unit_rate = fields.Monetary('Unit Rate', compute='_compute_amounts', store=True)
    material_amount = fields.Monetary(compute='_compute_amounts', store=True)
    labour_amount = fields.Monetary(compute='_compute_amounts', store=True)
    equipment_amount = fields.Monetary(compute='_compute_amounts', store=True)
    subcontract_amount = fields.Monetary(compute='_compute_amounts', store=True)
    overhead_amount = fields.Monetary(compute='_compute_amounts', store=True)
    total = fields.Monetary('Amount', compute='_compute_amounts', store=True)

    @api.depends('quantity', 'material_rate', 'labour_rate', 'equipment_rate', 'subcontract_rate', 'overhead_rate',
                 'display_type')
    def _compute_amounts(self):
        for l in self:
            rate = 0.0
            for c in COMPONENTS:
                amount = 0.0 if l.display_type else l.quantity * l[c + '_rate']
                l[c + '_amount'] = amount
                rate += l[c + '_rate']
            l.unit_rate = 0.0 if l.display_type else rate
            l.total = 0.0 if l.display_type else l.quantity * rate

    @api.onchange('product_id')
    def _onchange_product_id(self):
        if self.product_id:
            self.name = self.product_id.display_name
            self.uom_id = self.product_id.uom_id
            self.material_rate = self.product_id.standard_price


class ConstructionBoqImport(models.TransientModel):
    _name = 'construction.boq.import'
    _description = 'Import BOQ Lines'

    boq_id = fields.Many2one('construction.boq', required=True)
    file = fields.Binary(required=True)
    filename = fields.Char()

    def action_import(self):
        data = self.file  # Odoo 20 gives the raw content, older versions base64
        data = data.content if hasattr(data, 'content') else base64.b64decode(data)
        if (self.filename or '').lower().endswith('.csv'):
            text = data.decode('utf-8-sig', errors='replace')
            rows = list(csv.reader(io.StringIO(text)))[1:]
        else:
            try:
                import openpyxl
            except ImportError as e:
                raise UserError(self.env._('Reading Excel files needs the openpyxl library. Save the file as CSV instead.')) from e
            ws = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
            rows = [r for r in ws.iter_rows(min_row=2, values_only=True)]
        lines = self.boq_id.import_rows(rows)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'message': self.env._('%s lines imported.', len(lines)),
            'next': {'type': 'ir.actions.act_window_close'}}}


class ProjectProjectBoq(models.Model):
    _inherit = 'project.project'

    boq_ids = fields.One2many('construction.boq', 'project_id', 'BOQs')
    boq_count = fields.Integer(compute='_compute_boq')
    budget_total = fields.Monetary('Budget', compute='_compute_boq')
    tender_total = fields.Monetary('Tender Price', compute='_compute_boq')

    def _compute_boq(self):
        for rec in self:
            approved = rec.boq_ids.filtered(lambda b: b.state == 'approved')
            rec.boq_count = len(rec.boq_ids)
            rec.budget_total = sum(approved.mapped('total_cost'))
            rec.tender_total = sum(approved.mapped('tender_price'))

    def action_view_boqs(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('BOQs'), 'res_model': 'construction.boq',
                'view_mode': 'list,form', 'domain': [('project_id', '=', self.id)],
                'context': {'default_project_id': self.id}}
