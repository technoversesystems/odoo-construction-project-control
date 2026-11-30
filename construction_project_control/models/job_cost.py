from odoo import api, fields, models


class ConstructionCostLedger(models.Model):
    _inherit = 'construction.cost.ledger'

    @api.model
    def _sync_source(self, records, entry_type, vals_list):
        """Replace the ledger entries of a source document by vals_list (each with project_id, amount...)."""
        if not records:
            return
        self.sudo().search([('res_model', '=', records._name), ('res_id', 'in', records.ids),
                            ('entry_type', '=', entry_type)]).unlink()
        vals_list = [dict(v, res_model=records._name, entry_type=entry_type) for v in vals_list if v.get('amount')]
        if vals_list:
            self.sudo().create(vals_list)
        self.env['project.project'].browse({v['project_id'] for v in vals_list})._check_cost_overrun()


class ProjectProjectCost(models.Model):
    _inherit = 'project.project'

    cost_budget = fields.Monetary('Budget Cost', compute='_compute_job_cost')
    cost_committed = fields.Monetary('Committed', compute='_compute_job_cost')
    cost_actual = fields.Monetary('Actual Cost', compute='_compute_job_cost')
    cost_remaining = fields.Monetary('Budget Remaining', compute='_compute_job_cost')
    cost_used_percent = fields.Float('Budget Used (%)', compute='_compute_job_cost')
    cost_overrun = fields.Boolean('Over Budget', compute='_compute_job_cost')

    def _cost_totals(self):
        groups = self.env['construction.cost.ledger'].sudo()._read_group(
            [('project_id', 'in', self.ids)], ['project_id', 'entry_type'], ['amount:sum'])
        res = {}
        for project, kind, amount in groups:
            res.setdefault(project.id, {})[kind] = amount
        return res

    def _compute_job_cost(self):
        totals = self._cost_totals()
        for rec in self:
            t = totals.get(rec.id, {})
            rec.cost_budget, rec.cost_committed, rec.cost_actual = t.get('budget', 0.0), t.get('committed', 0.0), t.get('actual', 0.0)
            rec.cost_remaining = rec.cost_budget - rec.cost_committed - rec.cost_actual
            rec.cost_used_percent = 100.0 * (rec.cost_actual + rec.cost_committed) / rec.cost_budget if rec.cost_budget else 0.0
            rec.cost_overrun = bool(rec.cost_budget) and rec.cost_remaining < 0

    def _check_cost_overrun(self):
        """Warn the site engineer (or project manager) once per cost code that goes over budget."""
        groups = self.env['construction.cost.ledger'].sudo()._read_group(
            [('project_id', 'in', self.ids)], ['project_id', 'cost_code_id', 'entry_type'], ['amount:sum'])
        data = {}
        for project, code, kind, amount in groups:
            data.setdefault((project, code), {})[kind] = amount
        todo = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        for (project, code), t in data.items():
            budget, used = t.get('budget', 0.0), t.get('actual', 0.0) + t.get('committed', 0.0)
            if not budget or used <= budget:
                continue
            summary = self.env._('Over budget: %s', code.display_name if code else self.env._('No cost code'))
            if project.activity_ids.filtered(lambda a: a.summary == summary):
                continue
            user = project.site_engineer_id or project.user_id or self.env.user
            project.sudo().activity_schedule(
                activity_type_id=todo.id if todo else False, summary=summary, user_id=user.id,
                note=self.env._('Budget %(b).2f, committed + actual %(u).2f.', b=budget, u=used))

    def action_view_cost_ledger(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('Job Cost'), 'res_model': 'construction.cost.ledger',
                'view_mode': 'pivot,list', 'domain': [('project_id', '=', self.id)]}


# ---------------------------------------------------------------------- purchase: committed cost
class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    construction_project_id = fields.Many2one('project.project', 'Construction Site', domain=[('is_construction', '=', True)])
    construction_phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', construction_project_id)]")

    def _sync_committed(self):
        vals = []
        for line in self.order_line.filtered(lambda l: l.order_id.construction_project_id and l.order_id.state in ('purchase', 'done')):
            billed = sum(-l.quantity if l.move_id.move_type == 'in_refund' else l.quantity
                         for l in line.invoice_lines if l.move_id.state == 'posted')
            open_qty = max(0.0, line.product_qty - billed)
            amount = line.price_subtotal * open_qty / line.product_qty if line.product_qty else 0.0
            vals.append({'project_id': line.order_id.construction_project_id.id, 'phase_id': line.order_id.construction_phase_id.id,
                         'cost_code_id': line.cost_code_id.id, 'cost_type': 'material', 'res_id': line.order_id.id,
                         'date': line.order_id.date_approve or fields.Date.context_today(self), 'amount': amount,
                         'name': '%s - %s' % (line.order_id.name, line.name), 'company_id': line.company_id.id})
        self.env['construction.cost.ledger']._sync_source(self, 'committed', vals)

    def button_confirm(self):
        res = super().button_confirm()
        self._sync_committed()
        return res

    def button_cancel(self):
        res = super().button_cancel()
        self._sync_committed()
        return res


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')

    def _prepare_account_move_line(self, move=False):
        vals = super()._prepare_account_move_line(move)
        if self.order_id.construction_project_id:
            vals.update(construction_project_id=self.order_id.construction_project_id.id,
                        construction_phase_id=self.order_id.construction_phase_id.id, cost_code_id=self.cost_code_id.id)
        return vals


# ---------------------------------------------------------------------- vendor bills: actual cost
class AccountMove(models.Model):
    _inherit = 'account.move'

    def _sync_construction_cost(self):
        moves = self.filtered(lambda m: m.move_type in ('in_invoice', 'in_refund'))
        vals = []
        for line in moves.line_ids.filtered(lambda l: l.construction_project_id and l.display_type == 'product'):
            if line.move_id.state != 'posted':
                continue
            sign = -1 if line.move_id.move_type == 'in_refund' else 1
            vals.append({'project_id': line.construction_project_id.id, 'phase_id': line.construction_phase_id.id,
                         'cost_code_id': line.cost_code_id.id, 'cost_type': line.cost_code_id.category == 'subcontract' and 'subcontract' or 'material',
                         'res_id': line.move_id.id, 'date': line.date, 'amount': sign * line.price_subtotal,
                         'name': '%s - %s' % (line.move_id.name, line.name or ''), 'company_id': line.company_id.id})
        self.env['construction.cost.ledger']._sync_source(moves, 'actual', vals)
        moves.line_ids.purchase_line_id.order_id.filtered('construction_project_id')._sync_committed()

    def _post(self, soft=True):
        res = super()._post(soft)
        self._sync_construction_cost()
        return res

    def button_draft(self):
        res = super().button_draft()
        self._sync_construction_cost()
        return res

    def button_cancel(self):
        res = super().button_cancel()
        self._sync_construction_cost()
        return res


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    construction_project_id = fields.Many2one('project.project', 'Construction Site', index='btree_not_null',
                                              domain=[('is_construction', '=', True)])
    construction_phase_id = fields.Many2one('construction.phase', 'Phase')
    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')


# ---------------------------------------------------------------------- stock issued to site: actual cost
class StockPicking(models.Model):
    _inherit = 'stock.picking'

    construction_project_id = fields.Many2one('project.project', 'Construction Site', domain=[('is_construction', '=', True)])
    construction_phase_id = fields.Many2one('construction.phase', 'Phase', domain="[('project_id', '=', construction_project_id)]")


class StockMove(models.Model):
    _inherit = 'stock.move'

    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')

    def _construction_qty(self):
        return self.quantity

    def _sync_construction_cost(self):
        pickings = self.picking_id.filtered('construction_project_id')
        vals = []
        for move in pickings.move_ids.filtered(lambda m: m.state == 'done'):
            sign = 1 if move.location_id.usage == 'internal' and move.location_dest_id.usage != 'internal' else \
                -1 if move.location_dest_id.usage == 'internal' and move.location_id.usage != 'internal' else 0
            if not sign or move.picking_id.picking_type_id.code == 'incoming' and move.purchase_line_id:
                continue  # receipts from purchases are costed by the vendor bill
            p = move.picking_id
            vals.append({'project_id': p.construction_project_id.id, 'phase_id': p.construction_phase_id.id,
                         'cost_code_id': move.cost_code_id.id, 'cost_type': 'material', 'res_id': p.id,
                         'date': (move.date or fields.Datetime.now()).date(), 'company_id': move.company_id.id,
                         'amount': sign * move._construction_qty() * move.product_id.standard_price,
                         'name': '%s%s - %s' % (self.env._('Wastage - ') if p.construction_wastage else '', p.name, move.product_id.display_name)})
        self.env['construction.cost.ledger']._sync_source(pickings, 'actual', vals)

    def _action_done(self, cancel_backorder=False):
        moves = super()._action_done(cancel_backorder=cancel_backorder)
        moves._sync_construction_cost()
        return moves


# ---------------------------------------------------------------------- timesheets: labour cost
class AccountAnalyticLine(models.Model):
    _inherit = 'account.analytic.line'

    cost_code_id = fields.Many2one('construction.cost.code', 'Cost Code')

    def _sync_construction_cost(self):
        lines = self.exists().filtered(lambda l: l.project_id.is_construction)
        vals = [{'project_id': l.project_id.id, 'phase_id': l.task_id.phase_id.id, 'cost_type': 'labour',
                 'cost_code_id': (l.cost_code_id or self.env.ref('construction_project_control.cc_0801', raise_if_not_found=False)).id,
                 'res_id': l.id, 'date': l.date, 'amount': -l.amount, 'name': l.name, 'company_id': l.company_id.id}
                for l in lines]
        self.env['construction.cost.ledger']._sync_source(self, 'actual', vals)

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.filtered('project_id')._sync_construction_cost()
        return lines

    def write(self, vals):
        res = super().write(vals)
        if {'amount', 'unit_amount', 'project_id', 'task_id', 'cost_code_id', 'date'} & set(vals):
            self._sync_construction_cost()
        return res

    def unlink(self):
        self.env['construction.cost.ledger'].sudo().search([('res_model', '=', self._name), ('res_id', 'in', self.ids)]).unlink()
        return super().unlink()
