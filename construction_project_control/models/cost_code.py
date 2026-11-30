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

    code = fields.Char(required=True, index=True)
    name = fields.Char(required=True, translate=True)
    category = fields.Selection(CATEGORIES, required=True, default='civil')
    parent_id = fields.Many2one('construction.cost.code', 'Parent', index=True, ondelete='restrict')
    parent_path = fields.Char(index=True)
    child_ids = fields.One2many('construction.cost.code', 'parent_id')
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda s: s.env.company)
    note = fields.Text()


    def name_get(self):
        return [(rec.id, '[%s] %s' % (rec.code, rec.name) if rec.code else rec.name) for rec in self]

    @api.model
    def _name_search(self, name='', args=None, operator='ilike', limit=100, name_get_uid=None):
        if name:
            args = ['|', ('code', operator, name), ('name', operator, name)] + list(args or [])
            return self._search(args, limit=limit, access_rights_uid=name_get_uid)
        return super()._name_search(name, args, operator, limit, name_get_uid)
