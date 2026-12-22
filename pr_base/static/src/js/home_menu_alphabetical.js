/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { HomeMenu } from "@web_enterprise/webclient/home_menu/home_menu";

patch(HomeMenu.prototype, {
    get displayedApps() {
        return [...super.displayedApps].sort((a, b) =>
            (a.label || "").localeCompare(b.label || "", undefined, {
                sensitivity: "base",
                numeric: true,
            })
        );
    },

    _enableAppsSorting() {
        return false;
    },
});
