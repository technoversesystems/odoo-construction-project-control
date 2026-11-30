import base64
import io

from odoo import api, fields, models, _


class ConstructionDashboard(models.AbstractModel):
    _name = 'construction.dashboard'
    _description = 'Construction Dashboard'

    @api.model
    def get_data(self):
        sites = self.env['project.project'].search([('is_construction', '=', True), ('site_stage', '!=', 'closed')])
        rows = [{'id': s.id, 'name': s.name, 'code': s.site_code or '', 'stage': dict(s._fields['site_stage'].selection).get(s.site_stage),
                 'progress': round(s.site_progress, 1), 'budget': s.cost_budget, 'actual': s.cost_actual + s.cost_committed,
                 'used': round(s.cost_used_percent, 1), 'overrun': s.cost_overrun, 'contract': s.contract_value,
                 'billed': s.billed_to_client, 'snags': s.open_snag_count, 'rfis': s.open_rfi_count} for s in sites]
        cur = self.env.company.currency_id
        count = lambda m, d: self.env[m].search_count(d)  # noqa: E731
        today = fields.Date.context_today(self)
        return {
            'currency': cur.symbol or cur.name,
            'kpi': {
                'sites': len(sites), 'contract': sum(sites.mapped('contract_value')), 'billed': sum(r['billed'] for r in rows),
                'budget': sum(r['budget'] for r in rows), 'cost': sum(r['actual'] for r in rows),
                'over': len([r for r in rows if r['overrun']]),
                'mr': count('construction.requisition', [('state', 'in', ('submitted', 'second'))]),
                'snags': count('construction.snag', [('state', '!=', 'verified')]),
                'rfis': count('construction.rfi', [('state', '=', 'open')]),
                'incidents': count('construction.incident', [('state', '!=', 'closed')]),
                'dpr_today': count('construction.dpr', [('date', '=', today)]),
                'breakdowns': count('construction.equipment', [('state', '=', 'breakdown')]),
            },
            'sites': rows,
        }


class ProjectProjectReports(models.Model):
    _inherit = 'project.project'

    def _job_cost_rows(self):
        self.ensure_one()
        groups = self.env['construction.cost.ledger'].sudo()._read_group17(
            [('project_id', '=', self.id)], ['cost_code_id', 'entry_type'], ['amount:sum'])
        data = {}
        for code, kind, amount in groups:
            data.setdefault(code, {'budget': 0.0, 'committed': 0.0, 'actual': 0.0})[kind] = amount
        rows = []
        for code in sorted(data, key=lambda c: c.code or 'zz'):
            d = data[code]
            rows.append({'code': code.code or '', 'name': code.name or _('No cost code'), **d,
                         'remaining': d['budget'] - d['committed'] - d['actual']})
        return rows

    def action_print_job_cost(self):
        return self.env.ref('construction_project_control.action_report_job_cost').report_action(self)

    def action_export_job_cost(self):
        self.ensure_one()
        import xlsxwriter
        buf = io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {'in_memory': True})
        ws = wb.add_worksheet('Job Cost')
        bold = wb.add_format({'bold': True, 'bg_color': '#DDEBF7', 'border': 1})
        money = wb.add_format({'num_format': '#,##0.00'})
        ws.write(0, 0, '%s - %s' % (self.site_code or '', self.name), wb.add_format({'bold': True, 'font_size': 14}))
        ws.write_row(2, 0, ['Code', 'Cost Code', 'Budget', 'Committed', 'Actual', 'Remaining'], bold)
        rows = self._job_cost_rows()
        for i, r in enumerate(rows, 3):
            ws.write_row(i, 0, [r['code'], r['name']])
            ws.write_row(i, 2, [r['budget'], r['committed'], r['actual'], r['remaining']], money)
        end = 3 + len(rows)
        ws.write(end, 1, 'Total', bold)
        for col in range(2, 6):
            c = chr(65 + col)
            ws.write_formula(end, col, '=SUM(%s4:%s%d)' % (c, c, end), money)
        ws.set_column(1, 1, 36)
        ws.set_column(2, 5, 16)
        wb.close()
        att = self.env['ir.attachment'].create({'name': 'Job Cost %s.xlsx' % (self.site_code or self.name), 'raw': buf.getvalue(),
                                                'res_model': self._name, 'res_id': self.id})
        return {'type': 'ir.actions.act_url', 'url': '/web/content/%s?download=true' % att.id, 'target': 'self'}
