"""Odoo <= 16: the 17+ _read_group(domain, groupby, aggregates) API on top of read_group."""
from odoo import models


def _read_group17(self, domain, groupby=(), aggregates=(), **kw):
    fields_ = []
    for agg in aggregates:
        if agg != '__count':
            fname, func = agg.split(':')
            fields_.append('%s:%s' % (fname, func))
    rows = self.read_group(domain, fields_ + list(groupby), list(groupby), lazy=False)
    out = []
    for row in rows:
        vals = []
        for g in groupby:
            field = self._fields[g]
            value = row[g]
            if field.type == 'many2one':
                value = self.env[field.comodel_name].browse(value[0] if value else [])
            vals.append(value)
        for agg in aggregates:
            vals.append(row['__count'] if agg == '__count' else row[agg.split(':')[0]] or 0.0)
        out.append(tuple(vals))
    return out


models.BaseModel._read_group17 = _read_group17
