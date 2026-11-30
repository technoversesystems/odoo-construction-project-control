/** @odoo-module **/
import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class ConstructionDashboard extends Component {
    static template = "construction_project_control.Dashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({ data: null });
        onWillStart(() => this.load());
    }
    async load() {
        this.state.data = await this.orm.call("construction.dashboard", "get_data", []);
    }
    fmt(value) {
        return Math.round(value || 0).toLocaleString();
    }
    openSite(id) {
        this.action.doAction({ type: "ir.actions.act_window", res_model: "project.project", res_id: id, views: [[false, "form"]] });
    }
    open(model, domain, name) {
        this.action.doAction({ type: "ir.actions.act_window", name, res_model: model, domain, views: [[false, "list"], [false, "form"]] });
    }
}

registry.category("actions").add("construction_project_control.dashboard", ConstructionDashboard);
