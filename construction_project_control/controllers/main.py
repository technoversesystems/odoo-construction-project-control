import base64

from odoo import fields, http
from odoo.http import request

from odoo.addons.portal.controllers.portal import CustomerPortal


class ConstructionPortal(CustomerPortal):

    def _my_sites(self):
        partner = request.env.user.partner_id.commercial_partner_id
        return request.env['project.project'].sudo().search([('is_construction', '=', True),
                                                             ('partner_id', 'child_of', partner.id)])

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        if 'site_count' in counters:
            values['site_count'] = len(self._my_sites())
        return values

    @http.route('/my/sites', type='http', auth='user', website=True)
    def my_sites(self, **kw):
        values = self._prepare_portal_layout_values()
        values.update(sites=self._my_sites(), page_name='sites')
        return request.render('construction_project_control.portal_my_sites', values)

    @http.route('/my/sites/<int:site_id>', type='http', auth='user', website=True)
    def my_site(self, site_id, **kw):
        site = self._my_sites().filtered(lambda s: s.id == site_id)
        if not site:
            raise request.not_found()
        env = request.env
        values = self._prepare_portal_layout_values()
        values.update({
            'site': site, 'page_name': 'sites', 'message': kw.get('message'),
            'dprs': env['construction.dpr'].sudo().search([('project_id', '=', site.id), ('state', '=', 'approved')], limit=10),
            'bills': env['construction.ra.bill'].sudo().search([('project_id', '=', site.id), ('bill_type', '=', 'client'),
                                                                 ('state', '=', 'approved')]),
            'variations': env['construction.variation'].sudo().search([('project_id', '=', site.id), ('state', '!=', 'draft')]),
        })
        return request.render('construction_project_control.portal_my_site', values)

    @http.route('/my/sites/<int:site_id>/variation/<int:vo_id>/<string:decision>', type='http', auth='user', methods=['POST'], website=True)
    def my_variation(self, site_id, vo_id, decision, **kw):
        site = self._my_sites().filtered(lambda s: s.id == site_id)
        vo = request.env['construction.variation'].sudo().browse(vo_id).exists()
        if not site or not vo or vo.project_id != site or vo.state != 'submitted' or decision not in ('approve', 'reject'):
            raise request.not_found()
        if decision == 'approve':
            vo.action_approve(request.env.user.name)
        else:
            vo.action_reject()
        vo.message_post(body='%s %s on the customer portal.' % (request.env.user.name, 'approved' if decision == 'approve' else 'rejected'))
        return request.redirect('/my/sites/%s?message=%s' % (site.id, decision))


class ConstructionMobile(http.Controller):

    @http.route('/construction/dpr', type='http', auth='user', methods=['GET', 'POST'], csrf=True)
    def mobile_dpr(self, **post):
        user = request.env.user
        if not user.has_group('construction_project_control.group_construction_user'):
            raise request.not_found()
        sites = request.env['project.project'].search([('is_construction', '=', True), ('site_stage', '!=', 'closed')])
        values = {'sites': sites, 'done': False, 'error': False, 'today': fields.Date.context_today(user)}
        if request.httprequest.method == 'POST':
            site = sites.filtered(lambda s: str(s.id) == post.get('site_id'))
            dpr = request.env['construction.dpr'].search([('project_id', '=', site.id), ('date', '=', values['today'])], limit=1)
            if not site:
                values['error'] = 'Choose a site.'
            elif dpr and dpr.state != 'draft':
                values['error'] = 'Today\'s report for this site is already submitted.'
            else:
                vals = {'weather': post.get('weather') or 'clear', 'issues': post.get('issues'),
                        'labour_ids': [(5, 0, 0), (0, 0, {'trade': 'Workers', 'count': int(post.get('workers') or 0)})],
                        'work_ids': [(0, 0, {'name': post['work_done']})] if post.get('work_done') else []}
                dpr = dpr.write(vals) and dpr if dpr else request.env['construction.dpr'].create(dict(vals, project_id=site.id))
                files = request.httprequest.files.getlist('photos')
                atts = request.env['ir.attachment'].create([{'name': f.filename, 'datas': base64.b64encode(f.read()),
                                                             'res_model': 'construction.dpr', 'res_id': dpr.id} for f in files if f.filename])
                dpr.photo_ids = [(4, a.id) for a in atts]
                values['done'] = dpr
        return request.render('construction_project_control.mobile_dpr', values)
