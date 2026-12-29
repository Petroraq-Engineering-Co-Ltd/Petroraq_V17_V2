/** @odoo-module **/

import { onWillUpdateProps } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { HomeMenu } from "@web_enterprise/webclient/home_menu/home_menu";

function sortAppsAlphabetically(apps) {
    apps.sort((a, b) =>
        (a.label || "").localeCompare(b.label || "", undefined, {
            sensitivity: "base",
            numeric: true,
        })
    );
}

patch(HomeMenu.prototype, {
    setup() {
        super.setup(...arguments);
        const applyDefaultOrder = (apps) => {
            const homemenuConfig = JSON.parse(this.user.settings?.homemenu_config || "null");
            if (!homemenuConfig || !homemenuConfig.length) {
                sortAppsAlphabetically(apps);
            }
        };
        applyDefaultOrder(this.props.apps);
        onWillUpdateProps((nextProps) => {
            applyDefaultOrder(nextProps.apps);
        });
    },
});
