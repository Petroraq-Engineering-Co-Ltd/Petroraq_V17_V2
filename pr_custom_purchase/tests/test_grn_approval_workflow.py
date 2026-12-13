import base64

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class TestGrnApprovalWorkflow(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env["stock.warehouse"].search([
            ("company_id", "=", cls.env.company.id),
        ], limit=1)
        cls.picking_type = cls.warehouse.in_type_id
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_loc = cls.picking_type.default_location_dest_id or cls.warehouse.lot_stock_id
        cls.partner = cls.env["res.partner"].create({"name": "GRN Workflow Vendor"})
        cls.product = cls.env["product.product"].create({
            "name": "GRN Workflow Product",
            "type": "product",
        })
        cls.qc_user = cls._create_user("grn.wf.qc", ["pr_custom_purchase.inventory_qc", "stock.group_stock_user"])
        cls.admin_user = cls._create_user("grn.wf.admin", ["pr_custom_purchase.inventory_admin", "stock.group_stock_manager"])

    @classmethod
    def _create_user(cls, login, group_xmlids):
        group_ids = [cls.env.ref(xmlid).id for xmlid in group_xmlids]
        group_ids.append(cls.env.ref("base.group_user").id)
        return cls.env["res.users"].create({
            "name": login,
            "login": login,
            "email": f"{login}@example.com",
            "company_id": cls.env.company.id,
            "company_ids": [(4, cls.env.company.id)],
            "groups_id": [(6, 0, group_ids)],
        })

    def _create_incoming_picking(self, done_qty=0.0):
        picking = self.env["stock.picking"].create({
            "partner_id": self.partner.id,
            "picking_type_id": self.picking_type.id,
            "location_id": self.supplier_loc.id,
            "location_dest_id": self.stock_loc.id,
            "move_ids": [(0, 0, {
                "name": self.product.display_name,
                "product_id": self.product.id,
                "product_uom": self.product.uom_id.id,
                "product_uom_qty": 5.0,
                "quantity": done_qty,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock_loc.id,
            })],
        })
        picking.action_confirm()
        return picking

    def test_grn_requires_submit_before_dashboard_and_follows_srn_flow(self):
        picking = self._create_incoming_picking(done_qty=0.0)
        self.assertEqual(picking.receipt_approval_state_ui, "draft")
        self.assertFalse(picking.with_user(self.qc_user).is_current_user_approver)
        self.assertFalse(picking.with_user(self.admin_user).is_current_user_approver)

        if "hr.workspace.approval.dashboard" in self.env:
            qc_domain = self.env["hr.workspace.approval.dashboard"].with_user(self.qc_user)._grn_pending_domain()
            self.assertNotIn(picking.id, self.env["stock.picking"].sudo().search(qc_domain).ids)

        # Must fail without done quantity
        picking.move_ids.write({"quantity": 0.0})
        picking.move_line_ids.write({"quantity": 0.0})
        with self.assertRaisesRegex(UserError, "done quantity"):
            picking.action_send_for_approval()

        # Set done qty, still fails without attachment
        picking.move_ids.write({"quantity": 5.0})
        with self.assertRaisesRegex(UserError, "supporting documents"):
            picking.action_send_for_approval()

        # Attach supporting document and submit
        self.env["ir.attachment"].create({
            "name": "grn_delivery_note.pdf",
            "datas": base64.b64encode(b"delivery note"),
            "res_model": "stock.picking",
            "res_id": picking.id,
        })
        picking.action_send_for_approval()

        self.assertEqual(picking.receipt_approval_state_ui, "pending")
        self.assertTrue(picking.with_user(self.qc_user).is_current_user_approver)
        self.assertFalse(picking.with_user(self.admin_user).is_current_user_approver)
        self.assertIn(self.qc_user, picking.activity_ids.mapped("user_id"))

        if "hr.workspace.approval.dashboard" in self.env:
            qc_domain = self.env["hr.workspace.approval.dashboard"].with_user(self.qc_user)._grn_pending_domain()
            self.assertIn(picking.id, self.env["stock.picking"].sudo().search(qc_domain).ids)

        # QC approves -> moves to Admin dashboard & schedules Admin activity
        picking.with_user(self.qc_user).action_qc_approve_receipt()
        self.assertEqual(picking.receipt_approval_state_ui, "qc_approved")
        self.assertFalse(picking.with_user(self.qc_user).is_current_user_approver)
        self.assertTrue(picking.with_user(self.admin_user).is_current_user_approver)
        self.assertIn(self.admin_user, picking.activity_ids.mapped("user_id"))

        # Admin approves & validates -> done and leaves dashboard
        picking.with_user(self.admin_user).action_approve_receipt()
        self.assertEqual(picking.receipt_approval_state_ui, "approved")
        picking.with_user(self.admin_user).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.with_user(self.admin_user).is_current_user_approver)
        self.assertFalse(picking.activity_ids)
