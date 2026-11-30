from odoo import api, fields, models
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = 'res.company'

    construction_mr_limit = fields.Monetary('Second Approval Above', help='Material requisitions above this amount also need a Director approval. 0 = never.')
    construction_block_over_budget = fields.Boolean('Block Requisitions Over Budget')


class ProjectProjectStore(models.Model):
    _inherit = 'project.project'

    site_location_id = fields.Many2one('stock.location', 'Site Store', copy=False)
    requisition_count = fields.Integer(compute='_compute_requisition_count')

    def _compute_requisition_count(self):
        groups = self.env['construction.requisition']._read_group([('project_id', 'in', self.ids)], ['project_id'], ['__count'])
        counts = {p.id: c for p, c in groups}
        for rec in self:
            rec.requisition_count = counts.get(rec.id, 0)

    def _get_site_location(self):
        self.ensure_one()
        if not self.site_location_id:
            wh = self.env['stock.warehouse'].search([('company_id', '=', (self.company_id or self.env.company).id)], limit=1)
            self.site_location_id = self.env['stock.location'].create({
                'name': self.site_code or self.name, 'usage': 'internal', 'location_id': wh.view_location_id.id})
        return self.site_location_id

    def _remaining_budget(self, cost_code):
        rows = self.env['construction.cost.ledger'].sudo()._read_group(
            [('project_id', '=', self.id), ('cost_code_id', '=', cost_code.id)], ['entry_type'], ['amount:sum'])
        t = dict(rows)
        return t.get('budget', 0.0) - t.get('committed', 0.0) - t.get('actual', 0.0), bool(t.get('budget'))

    def action_view_requisitions(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('Material Requisitions'), 'res_model': 'construction.requisition',
                'view_mode': 'list,form', 'domain': [('project_id', '=', self.id)], 'context': {'default_project_id': self.id}}

    def action_issue_material(self, wastage=False):
        self.ensure_one()
        loc = self._get_site_location()
        ptype = self.env['stock.picking.type'].search([('code', '=', 'outgoing'), ('company_id', '=', (self.company_id or self.env.company).id)], limit=1)
        return {'type': 'ir.actions.act_window', 'res_model': 'stock.picking', 'view_mode': 'form',
                'name': self.env._('Report Wastage') if wastage else self.env._('Issue Material'),
                'context': {'default_picking_type_id': ptype.id, 'default_location_id': loc.id,
                            'default_location_dest_id': self.env.ref('construction_project_control.location_consumption').id,
                            'default_construction_project_id': self.id, 'default_construction_wastage': wastage}}

    def action_report_wastage(self):
        return self.action_issue_material(wastage=True)


class StockPickingWastage(models.Model):
    _inherit = 'stock.picking'

    construction_wastage = fields.Boolean('Wastage')
    construction_requisition_id = fields.Many2one('construction.requisition', 'Requisition', index='btree_not_null')


class PurchaseOrderMr(models.Model):
    _inherit = 'purchase.order'

    construction_requisition_id = fields.Many2one('construction.requisition', 'Requisition', index='btree_not_null')


class ConstructionRequisition(models.Model):
    _name = 'construction.requisition'
    _description = 'Material Requisition'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(default='/', copy=False, readonly=True)
    project_id = fields.Many2one('project.project', 'Site', required=True, tracking=True, domain=[('is_construction', '=', True)])
    phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', project_id)]")
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    requested_by = fields.Many2one('res.users', default=lambda s: s.env.user, tracking=True)
    date = fields.Date(default=fields.Date.context_today, required=True)
    date_required = fields.Date('Needed By', required=True, default=fields.Date.context_today)
    priority = fields.Selection([('0', 'Normal'), ('1', 'Urgent')], default='0')
    state = fields.Selection([('draft', 'Draft'), ('submitted', 'Waiting Approval'), ('second', 'Waiting Director'),
                              ('approved', 'Approved'), ('done', 'Done'), ('rejected', 'Rejected'), ('cancel', 'Cancelled')],
                             default='draft', tracking=True, copy=False)
    line_ids = fields.One2many('construction.requisition.line', 'requisition_id', copy=True)
    amount = fields.Monetary('Estimated Amount', compute='_compute_amount', store=True)
    over_budget = fields.Boolean(compute='_compute_amount', store=True)
    approved_by = fields.Many2one('res.users', copy=False, readonly=True)
    purchase_ids = fields.One2many('purchase.order', 'construction_requisition_id')
    picking_ids = fields.One2many('stock.picking', 'construction_requisition_id')
    note = fields.Text()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('construction.requisition') or '/'
        return super().create(vals_list)

    @api.depends('line_ids.amount', 'line_ids.over_budget')
    def _compute_amount(self):
        for rec in self:
            rec.amount = sum(rec.line_ids.mapped('amount'))
            rec.over_budget = any(rec.line_ids.mapped('over_budget'))

    def _check_state(self, states):
        if any(r.state not in states for r in self):
            raise UserError(self.env._('This action is not possible in the current status.'))

    def action_submit(self):
        self._check_state(['draft'])
        for rec in self:
            if not rec.line_ids:
                raise UserError(self.env._('Add the materials you need first.'))
            rec.line_ids._compute_budget()
            if rec.over_budget:
                if rec.company_id.construction_block_over_budget:
                    raise UserError(self.env._('Some materials are over the remaining budget of their cost code.'))
                rec.message_post(body=self.env._('Warning: some materials are over the remaining budget of their cost code.'))
        self.write({'state': 'submitted'})

    def action_approve(self):
        self._check_state(['submitted', 'second'])
        director = self.env.user.has_group('construction_project_control.group_construction_director')
        for rec in self:
            limit = rec.company_id.construction_mr_limit
            if rec.state == 'submitted' and limit and rec.amount > limit and not director:
                rec.write({'state': 'second', 'approved_by': self.env.uid})
                continue
            if rec.state == 'second' and not director:
                raise UserError(self.env._('Only a Construction Director can give the second approval.'))
            rec.write({'state': 'approved', 'approved_by': self.env.uid})

    def action_reject(self):
        self._check_state(['submitted', 'second'])
        self.write({'state': 'rejected'})

    def action_cancel(self):
        self._check_state(['draft', 'submitted', 'second', 'approved', 'rejected'])
        self.write({'state': 'cancel'})

    def action_draft(self):
        self._check_state(['rejected', 'cancel'])
        self.write({'state': 'draft'})

    def action_create_purchase(self):
        self._check_state(['approved'])
        POs = self.env['purchase.order']
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: l.source == 'purchase' and l.qty_to_order > 0)
            if not lines:
                continue
            if lines.filtered(lambda l: not l.vendor_id):
                raise UserError(self.env._('Choose a vendor on every line to purchase.'))
            for vendor in lines.vendor_id:
                vlines = lines.filtered(lambda l: l.vendor_id == vendor)
                POs |= POs.create({
                    'partner_id': vendor.id, 'origin': rec.name, 'construction_requisition_id': rec.id,
                    'construction_project_id': rec.project_id.id, 'construction_phase_id': rec.phase_id.id,
                    'order_line': [(0, 0, {'product_id': l.product_id.id, 'name': l.name or l.product_id.display_name,
                                           'product_qty': l.qty_to_order, 'price_unit': l.price_unit, 'cost_code_id': l.cost_code_id.id,
                                           'date_planned': rec.date_required, 'requisition_line_id': l.id}) for l in vlines]})
        self._check_done()
        return POs

    def action_create_transfer(self):
        self._check_state(['approved'])
        Picking = self.env['stock.picking']
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: l.source == 'stock' and l.qty_to_order > 0)
            if not lines:
                continue
            wh = self.env['stock.warehouse'].search([('company_id', '=', rec.company_id.id)], limit=1)
            dest = rec.project_id._get_site_location()
            picking = Picking.create({
                'picking_type_id': wh.int_type_id.id, 'location_id': wh.lot_stock_id.id, 'location_dest_id': dest.id,
                'origin': rec.name, 'construction_requisition_id': rec.id, 'construction_project_id': rec.project_id.id,
                'construction_phase_id': rec.phase_id.id,
                'move_ids': [(0, 0, {**({'name': l.name or l.product_id.display_name} if 'name' in self.env['stock.move']._fields else {}),
                                     'product_id': l.product_id.id, 'product_uom_qty': l.qty_to_order, 'product_uom': l.uom_id.id,
                                     'location_id': wh.lot_stock_id.id, 'location_dest_id': dest.id, 'cost_code_id': l.cost_code_id.id,
                                     'requisition_line_id': l.id}) for l in lines]})
            picking.action_confirm()
            Picking |= picking
        self._check_done()
        return Picking

    def _check_done(self):
        self.line_ids.invalidate_recordset(['qty_ordered', 'qty_to_order'])
        for rec in self.filtered(lambda r: r.state == 'approved'):
            if all(l.qty_to_order <= 0 for l in rec.line_ids):
                rec.state = 'done'

    def action_view_documents(self):
        self.ensure_one()
        model = self.env.context.get('doc_model', 'purchase.order')
        recs = self.purchase_ids if model == 'purchase.order' else self.picking_ids
        return {'type': 'ir.actions.act_window', 'res_model': model, 'view_mode': 'list,form', 'domain': [('id', 'in', recs.ids)]}


class ConstructionRequisitionLine(models.Model):
    _name = 'construction.requisition.line'
    _description = 'Material Requisition Line'

    requisition_id = fields.Many2one('construction.requisition', required=True, ondelete='cascade', index=True)
    product_id = fields.Many2one('product.product', 'Material', required=True)
    name = fields.Char('Description')
    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')
    quantity = fields.Float(required=True, default=1.0, digits='Product Unit of Measure')
    uom_id = fields.Many2one('uom.uom', 'Unit', required=True)
    currency_id = fields.Many2one(related='requisition_id.currency_id')
    price_unit = fields.Monetary('Estimated Price')
    amount = fields.Monetary(compute='_compute_budget', store=True)
    source = fields.Selection([('purchase', 'Buy'), ('stock', 'From Store')], default='purchase', required=True)
    vendor_id = fields.Many2one('res.partner', 'Vendor')
    budget_remaining = fields.Monetary('Budget Left', compute='_compute_budget', store=True)
    over_budget = fields.Boolean(compute='_compute_budget', store=True)
    purchase_line_ids = fields.One2many('purchase.order.line', 'requisition_line_id')
    move_ids = fields.One2many('stock.move', 'requisition_line_id')
    qty_ordered = fields.Float('Ordered / Sent', compute='_compute_qty_ordered')
    qty_to_order = fields.Float(compute='_compute_qty_ordered')

    @api.onchange('product_id')
    def _onchange_product_id(self):
        if self.product_id:
            self.name = self.product_id.display_name
            self.uom_id = self.product_id.uom_id
            self.price_unit = self.product_id.standard_price
            seller = self.product_id.seller_ids[:1]
            self.vendor_id = seller.partner_id

    @api.depends('quantity', 'price_unit', 'cost_code_id', 'requisition_id.project_id')
    def _compute_budget(self):
        for l in self:
            l.amount = l.quantity * l.price_unit
            if l.cost_code_id and l.requisition_id.project_id:
                left, has_budget = l.requisition_id.project_id._remaining_budget(l.cost_code_id)
                l.budget_remaining = left
                l.over_budget = has_budget and l.amount > left
            else:
                l.budget_remaining, l.over_budget = 0.0, False

    def _compute_qty_ordered(self):
        for l in self:
            qty = sum(pl.product_qty for pl in l.purchase_line_ids if pl.order_id.state != 'cancel') + \
                sum(m.product_uom_qty for m in l.move_ids if m.state != 'cancel')
            l.qty_ordered = qty
            l.qty_to_order = max(0.0, l.quantity - qty)


class PurchaseOrderLineMr(models.Model):
    _inherit = 'purchase.order.line'

    requisition_line_id = fields.Many2one('construction.requisition.line', index='btree_not_null')


class StockMoveMr(models.Model):
    _inherit = 'stock.move'

    requisition_line_id = fields.Many2one('construction.requisition.line', index='btree_not_null')
