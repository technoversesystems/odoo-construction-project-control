from odoo import api, fields, models

CATEGORIES = [('earthwork', 'Earthwork'), ('civil', 'Civil & Structure'), ('masonry', 'Masonry & Plaster'),
              ('mep', 'MEP'), ('finishing', 'Finishing'), ('equipment', 'Plant & Equipment'),
              ('subcontract', 'Subcontract'), ('labour', 'Labour'), ('overhead', 'Site Overheads')]


class ConstructionCostCode(models.Model):
    _name = 'construction.cost.code'
    _description = 'Construction Cost Code'
    _order = 'code'
    _sql_constraints = [
        ('code_uniq', 'unique(code, company_id)', 'The cost code must be unique per company.'),
    ]
    _parent_store = True
    _rec_names_search = ['code', 'name']

    code = fields.Char(required=True, index=True)
    name = fields.Char(required=True, translate=True)
    category = fields.Selection(CATEGORIES, required=True, default='civil')
    parent_id = fields.Many2one('construction.cost.code', 'Parent', index=True, ondelete='restrict')
    parent_path = fields.Char(index=True)
    child_ids = fields.One2many('construction.cost.code', 'parent_id')
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda s: s.env.company)
    note = fields.Text()


    @api.depends('code', 'name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '[%s] %s' % (rec.code, rec.name) if rec.code else rec.name
