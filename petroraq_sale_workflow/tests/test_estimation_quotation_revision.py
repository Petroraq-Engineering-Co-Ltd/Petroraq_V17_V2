from datetime import date

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tools.float_utils import float_compare, float_round


class TestEstimationQuotationRevision(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({
            "name": "Quotation Revision Test Customer",
        })

    def _create_quotation(self):
        return self.env["sale.order"].create({
            "partner_id": self.partner.id,
        })

    def test_direct_quotation_revision_is_blocked(self):
        quotation = self._create_quotation()
        with self.assertRaises(UserError):
            quotation.copy_revision_with_context()

    def test_estimation_revision_creates_new_record_and_uses_r_labels(self):
        self.env.company.keep_name_so = False
        quotation = self._create_quotation()
        original_name = quotation.name

        revision_1 = quotation.with_context(
            revision_from_estimation=True
        ).copy_revision_with_context()
        self.assertNotEqual(revision_1.id, quotation.id)
        self.assertEqual(revision_1.name, "%s-R1" % original_name)
        self.assertEqual(revision_1.revision_number, 1)
        self.assertFalse(quotation.active)
        self.assertEqual(quotation.state, "cancel")

        revision_2 = revision_1.with_context(
            revision_from_estimation=True
        ).copy_revision_with_context()
        self.assertNotEqual(revision_2.id, revision_1.id)
        self.assertEqual(revision_2.name, "%s-R2" % original_name)
        self.assertEqual(revision_2.revision_number, 2)

    def test_estimation_own_revision_uses_r_labels(self):
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
        })
        original_name = estimation.name

        revision_1 = estimation.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()
        self.assertNotEqual(revision_1.id, estimation.id)
        self.assertEqual(revision_1.name, "%s-R1" % original_name)
        self.assertEqual(revision_1.revision_number, 1)
        self.assertFalse(estimation.active)

        revision_2 = revision_1.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()
        self.assertEqual(revision_2.name, "%s-R2" % original_name)
        self.assertEqual(revision_2.revision_number, 2)

    def test_revision_uses_next_available_number_when_r1_already_exists(self):
        self.env.company.keep_name_so = False
        quotation = self._create_quotation()
        original_name = quotation.name
        self.env["sale.order"].with_context(
            preserve_quotation_revision_name=True
        ).create({
            "partner_id": self.partner.id,
            "company_id": quotation.company_id.id,
            "name": "%s-R1" % original_name,
            "unrevisioned_name": original_name,
            "revision_number": 1,
            "active": False,
            "state": "cancel",
        })

        revision = quotation.with_context(
            revision_from_estimation=True
        ).copy_revision_with_context()
        self.assertEqual(revision.name, "%s-R2" % original_name)
        self.assertEqual(revision.revision_number, 2)

    def test_revised_estimation_opens_an_empty_quotation_revision(self):
        quotation = self._create_quotation()
        quotation.write({
            "overhead_percent": 10.0,
            "risk_percent": 5.0,
            "profit_percent": 20.0,
            "order_line": [(0, 0, {
                "display_type": "line_note",
                "name": "Previous quotation content",
            })],
        })
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        revised_estimation = estimation.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()

        revised_quotation = revised_estimation._ensure_sale_order()

        self.assertNotEqual(revised_quotation, quotation)
        self.assertEqual(revised_quotation.estimation_id, revised_estimation)
        self.assertFalse(revised_quotation.order_line)
        self.assertEqual(revised_quotation.overhead_percent, 0.0)
        self.assertEqual(revised_quotation.risk_percent, 0.0)
        self.assertEqual(revised_quotation.profit_percent, 0.0)

    def _prepare_confirmable_quotation(self, quotation=None):
        self.env.company.keep_name_so = False
        if not quotation:
            quotation = self._create_quotation()
        product = self.env["product.product"].create({
            "name": "Revision Test Product",
            "type": "consu",
            "list_price": 100.0,
        })
        attachment = self.env["ir.attachment"].create({
            "name": "customer-po.pdf",
            "type": "binary",
            "datas": "VGVzdCBDdXN0b21lciBQTw==",
            "res_model": "sale.order",
            "res_id": quotation.id,
        })
        credit_term = self.env.ref("petroraq_sale_workflow.payment_term_trading_credit")
        write_vals = {
            "order_line": [(0, 0, {
                "product_id": product.id,
                "product_uom_qty": 1.0,
                "price_unit": 100.0,
            })],
            "approval_state": "approved",
            "confirmation_approval_state": "approved",
            "po_number": "PO-REV-001",
            "po_date": date.today(),
            "customer_po_attachment_ids": [(6, 0, attachment.ids)],
            "note": "<p>Test terms and conditions</p>",
        }
        if quotation.inquiry_type == "trading":
            write_vals["payment_term_id"] = credit_term.id
        else:
            write_vals["project_attachment_ids"] = [(6, 0, attachment.ids)]
        quotation.with_context(skip_confirmation_approval_reset=True).write(write_vals)
        return quotation

    def test_revised_estimation_creates_quotation_revision_when_so_already_confirmed(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        self.assertEqual(quotation.state, "sale")
        original_so_name = quotation.name
        self.assertIn("-SO-", original_so_name)

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        revised_estimation = estimation.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()

        # Creating quotation revision from estimation revision must succeed
        revised_quotation = revised_estimation._ensure_sale_order()

        self.assertNotEqual(revised_quotation, quotation)
        self.assertEqual(revised_quotation.state, "draft")
        self.assertIn("-SQ-", revised_quotation.name)
        # Original SO must remain active in the meantime
        self.assertTrue(quotation.active)
        self.assertEqual(quotation.state, "sale")

    def test_confirming_quotation_revision_creates_so_revision_of_existing_so(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        original_so_name = quotation.name
        self.assertIn("-SO-", original_so_name)

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        revised_estimation = estimation.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()

        revised_quotation = revised_estimation._ensure_sale_order()
        self._prepare_confirmable_quotation(revised_quotation)
        revised_quotation.action_confirm()

        self.assertEqual(revised_quotation.state, "sale")
        self.assertEqual(revised_quotation.name, "%s-R1" % original_so_name)
        self.assertEqual(revised_quotation.revision_number, 1)
        self.assertEqual(revised_quotation.unrevisioned_name, original_so_name)
        self.assertFalse(quotation.active)
        self.assertEqual(quotation.state, "cancel")
        self.assertEqual(quotation.current_revision_id, revised_quotation)

    def test_confirming_new_quotation_without_revision_creates_so_revision_if_so_exists(self):
        so_quotation = self._prepare_confirmable_quotation()
        so_quotation.action_confirm()
        original_so_name = so_quotation.name

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": so_quotation.id,
        })

        # Directly created quotation linked to this estimation (no revision chain on quotation itself)
        new_quotation = self._prepare_confirmable_quotation()
        new_quotation.write({"estimation_id": estimation.id})

        new_quotation.action_confirm()

        self.assertEqual(new_quotation.state, "sale")
        self.assertEqual(new_quotation.name, "%s-R1" % original_so_name)
        self.assertEqual(new_quotation.revision_number, 1)
        self.assertFalse(so_quotation.active)
        self.assertEqual(so_quotation.state, "cancel")

    def test_quotation_and_sale_order_revision_sequences_are_independent(self):
        quotation = self._prepare_confirmable_quotation()
        original_sq_name = quotation.name
        self.assertIn("-SQ-", original_sq_name)

        quotation.action_confirm()
        original_so_name = quotation.name
        self.assertIn("-SO-", original_so_name)

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })

        # Revise estimation -> Quotation Revision 1
        rev_est_1 = estimation.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()
        rev_quo_1 = rev_est_1._ensure_sale_order()
        self.assertEqual(rev_quo_1.name, "%s-R1" % original_sq_name)

        # Confirm Quotation Revision 1 -> Must become Sale Order Revision 1 (not R2!)
        self._prepare_confirmable_quotation(rev_quo_1)
        rev_quo_1.action_confirm()
        self.assertEqual(rev_quo_1.name, "%s-R1" % original_so_name)
        self.assertEqual(rev_quo_1.revision_number, 1)
        self.assertFalse(quotation.active)
        self.assertEqual(quotation.state, "cancel")

        # Revise estimation again -> Quotation Revision 2
        rev_est_2 = rev_est_1.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()
        rev_quo_2 = rev_est_2._ensure_sale_order()
        self.assertEqual(rev_quo_2.name, "%s-R2" % original_sq_name)

        # Confirm Quotation Revision 2 -> Must become Sale Order Revision 2
        self._prepare_confirmable_quotation(rev_quo_2)
        rev_quo_2.action_confirm()
        self.assertEqual(rev_quo_2.name, "%s-R2" % original_so_name)
        self.assertEqual(rev_quo_2.revision_number, 2)
        self.assertFalse(rev_quo_1.active)
        self.assertEqual(rev_quo_1.state, "cancel")

    def test_direct_confirm_blocked_by_posted_invoice_bypassing_estimation_flow(self):
        """The guard in _prepare_confirmed_so_data() must independently block
        a quotation confirmed straight into the same estimation/SO chain,
        without ever going through _ensure_sale_order()."""
        so_quotation = self._prepare_confirmable_quotation()
        so_quotation.action_confirm()
        invoice = so_quotation._create_invoices()
        invoice.action_post()

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": so_quotation.id,
        })
        new_quotation = self._prepare_confirmable_quotation()
        new_quotation.write({"estimation_id": estimation.id})

        with self.assertRaises(UserError):
            new_quotation.action_confirm()

    def _revise_via_estimation(self, quotation):
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        revised_estimation = estimation.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()
        revised_quotation = revised_estimation._ensure_sale_order()
        self._prepare_confirmable_quotation(revised_quotation)
        return revised_quotation

    def test_revision_blocked_when_fully_delivered_and_invoiced(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        for line in quotation.order_line.filtered(lambda l: not l.display_type and not l.is_downpayment):
            line.write({"qty_delivered": line.product_uom_qty})
        invoice = quotation._create_invoices()
        invoice.action_post()

        with self.assertRaises(UserError):
            self._revise_via_estimation(quotation)

    def test_revision_allowed_with_draft_invoice(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        invoice = quotation._create_invoices()
        self.assertEqual(invoice.state, "draft")

        revised_quotation = self._revise_via_estimation(quotation)
        revised_quotation.action_confirm()
        self.assertEqual(revised_quotation.state, "sale")
        self.assertFalse(quotation.active)
        self.assertEqual(quotation.state, "cancel")

    def test_revision_allowed_with_cancelled_invoice(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        invoice = quotation._create_invoices()
        invoice.button_cancel()
        self.assertEqual(invoice.state, "cancel")

        revised_quotation = self._revise_via_estimation(quotation)
        revised_quotation.action_confirm()
        self.assertEqual(revised_quotation.state, "sale")

    def test_revision_allowed_with_partial_delivery(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.order_line[0].with_context(skip_confirmation_approval_reset=True).write({"product_uom_qty": 10.0})
        quotation.action_confirm()
        picking = quotation.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))[:1]
        if picking:
            for move in picking.move_ids:
                move.quantity = 4.0
            picking.with_context(skip_backorder=True).button_validate()

        rev_action = quotation.action_revise_so()
        revised_quotation = self.env["sale.order"].browse(rev_action["res_id"])
        self._prepare_confirmable_quotation(revised_quotation)
        revised_quotation.order_line[0].with_context(skip_confirmation_approval_reset=True).write({"product_uom_qty": 12.0})
        revised_quotation.action_confirm()
        self.assertEqual(revised_quotation.state, "sale")
        self.assertEqual(revised_quotation.order_line[0].qty_delivered, 4.0)

    def test_revision_allowed_with_draft_delivery(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        picking_type = self.env["stock.picking.type"].search([("code", "=", "outgoing")], limit=1)
        self.env["stock.picking"].create({
            "sale_id": quotation.id,
            "partner_id": self.partner.id,
            "picking_type_id": picking_type.id,
            "location_id": picking_type.default_location_src_id.id,
            "location_dest_id": picking_type.default_location_dest_id.id,
        })

        revised_quotation = self._revise_via_estimation(quotation)
        revised_quotation.action_confirm()
        self.assertEqual(revised_quotation.state, "sale")

    def test_estimation_revision_allowed_when_fully_delivered_and_invoiced(self):
        """The "New Revision" button on the Estimation form (create_revision)
        must be allowed even when the linked SO is 100% delivered and invoiced."""
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        for line in quotation.order_line.filtered(lambda l: not l.display_type and not l.is_downpayment):
            line.write({"qty_delivered": line.product_uom_qty})
        invoice = quotation._create_invoices()
        invoice.action_post()

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        action = estimation.create_revision()
        revised_est = self.env["petroraq.estimation"].browse(action["res_id"])
        self.assertTrue(revised_est.exists())
        self.assertEqual(revised_est.state, "draft")

    def test_estimation_revision_allowed_with_draft_invoice(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        quotation._create_invoices()

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        revision = estimation.with_context(
            allow_estimation_write=True
        ).copy_revision_with_context()
        self.assertTrue(revision)
        self.assertFalse(estimation.active)

    def test_action_revise_so_creates_estimation_revision_only(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        quotation.write({"estimation_id": estimation.id})
        original_est_name = estimation.name

        result = quotation.action_revise_so()

        self.assertEqual(result["res_model"], "petroraq.estimation")
        new_estimation = self.env["petroraq.estimation"].browse(result["res_id"])
        self.assertEqual(new_estimation.name, "%s-R1" % original_est_name)
        self.assertFalse(estimation.active)

        # The Sales Order/Quotation itself must be completely untouched.
        self.assertTrue(quotation.active)
        self.assertEqual(quotation.state, "sale")
        self.assertFalse(new_estimation.sale_order_id)

    def test_action_revise_so_requires_sale_state(self):
        quotation = self._prepare_confirmable_quotation()
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        quotation.write({"estimation_id": estimation.id})
        with self.assertRaises(UserError):
            quotation.action_revise_so()

    def test_action_revise_so_requires_estimation(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        with self.assertRaises(UserError):
            quotation.action_revise_so()

    def test_action_revise_so_blocked_by_posted_invoice(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        quotation.write({"estimation_id": estimation.id})
        invoice = quotation._create_invoices()
        invoice.action_post()

        with self.assertRaises(UserError):
            quotation.action_revise_so()

    def test_work_order_revision_sequence_in_sale_order_chain(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        original_so_name = quotation.name
        self.assertIn("-SO-", original_so_name)

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })

        # 1. Create first Work Order for the original Sale Order
        wo_original = self.env["pr.work.order"].create({
            "sale_order_id": quotation.id,
            "partner_id": self.partner.id,
        })
        quotation.write({"work_order_id": wo_original.id})
        estimation.with_context(allow_estimation_write=True).write({"work_order_id": wo_original.id})
        original_wo_name = wo_original.name
        self.assertNotIn("-R", original_wo_name)
        self.assertEqual(wo_original.revision_number, 0)
        self.assertEqual(wo_original.unrevisioned_name, original_wo_name)

        # 2. Revise estimation -> Quotation Revision 1 -> Confirm to Sale Order Revision 1
        rev_est_1 = estimation.with_context(allow_estimation_write=True).copy_revision_with_context()
        rev_quo_1 = rev_est_1._ensure_sale_order()
        self._prepare_confirmable_quotation(rev_quo_1)
        rev_quo_1.action_confirm()
        self.assertEqual(rev_quo_1.name, "%s-R1" % original_so_name)
        # Verify the new SO revision starts with work_order_id = False
        self.assertFalse(rev_quo_1.work_order_id)

        # 3. Create Work Order for revised Sale Order -> Must be Work Order Revision 1
        wo_rev_1 = self.env["pr.work.order"].create({
            "sale_order_id": rev_quo_1.id,
            "partner_id": self.partner.id,
        })
        rev_quo_1.write({"work_order_id": wo_rev_1.id})
        rev_est_1.with_context(allow_estimation_write=True).write({"work_order_id": wo_rev_1.id})

        self.assertEqual(wo_rev_1.name, "%s-R1" % original_wo_name)
        self.assertEqual(wo_rev_1.revision_number, 1)
        self.assertEqual(wo_rev_1.unrevisioned_name, original_wo_name)

        # 4. Revise estimation again -> Quotation Revision 2 -> Confirm to Sale Order Revision 2
        rev_est_2 = rev_est_1.with_context(allow_estimation_write=True).copy_revision_with_context()
        rev_quo_2 = rev_est_2._ensure_sale_order()
        self._prepare_confirmable_quotation(rev_quo_2)
        rev_quo_2.action_confirm()
        self.assertEqual(rev_quo_2.name, "%s-R2" % original_so_name)

        # 5. Create Work Order for second revision -> Must be Work Order Revision 2
        wo_rev_2 = self.env["pr.work.order"].create({
            "sale_order_id": rev_quo_2.id,
            "partner_id": self.partner.id,
        })
        rev_quo_2.write({"work_order_id": wo_rev_2.id})
        rev_est_2.with_context(allow_estimation_write=True).write({"work_order_id": wo_rev_2.id})

        self.assertEqual(wo_rev_2.name, "%s-R2" % original_wo_name)
        self.assertEqual(wo_rev_2.revision_number, 2)
        self.assertEqual(wo_rev_2.unrevisioned_name, original_wo_name)

        # 6. Further Work Order creation in the same chain continues incrementing
        wo_rev_3 = self.env["pr.work.order"].create({
            "sale_order_id": rev_quo_2.id,
            "partner_id": self.partner.id,
        })
        self.assertEqual(wo_rev_3.name, "%s-R3" % original_wo_name)
        self.assertEqual(wo_rev_3.revision_number, 3)
        self.assertEqual(wo_rev_3.unrevisioned_name, original_wo_name)

    def test_work_order_new_revision_action(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()

        # 1. Create original Work Order
        wo_0 = self.env["pr.work.order"].create({
            "sale_order_id": quotation.id,
            "partner_id": self.partner.id,
        })
        base_name = wo_0.name
        self.assertNotIn("-R", base_name)
        self.assertEqual(wo_0.revision_number, 0)
        self.assertEqual(wo_0.state, "draft")

        # 2. Click "New Revision" on wo_0 -> creates R1
        action_1 = wo_0.action_new_revision()
        self.assertEqual(action_1.get("res_model"), "pr.work.order")
        wo_1 = self.env["pr.work.order"].browse(action_1["res_id"])

        self.assertEqual(wo_1.name, "%s-R1" % base_name)
        self.assertEqual(wo_1.revision_number, 1)
        self.assertEqual(wo_1.unrevisioned_name, base_name)
        self.assertEqual(wo_1.previous_revision_id.id, wo_0.id)
        self.assertEqual(wo_1.sale_order_id.id, quotation.id)
        self.assertEqual(wo_1.state, "draft")
        # Ensure original wo_0 is unchanged
        self.assertEqual(wo_0.name, base_name)
        self.assertEqual(wo_0.state, "draft")

        # 3. Click "New Revision" on wo_1 -> creates R2
        action_2 = wo_1.action_new_revision()
        wo_2 = self.env["pr.work.order"].browse(action_2["res_id"])

        self.assertEqual(wo_2.name, "%s-R2" % base_name)
        self.assertEqual(wo_2.revision_number, 2)
        self.assertEqual(wo_2.unrevisioned_name, base_name)
        self.assertEqual(wo_2.previous_revision_id.id, wo_1.id)
        self.assertEqual(wo_2.sale_order_id.id, quotation.id)
        # Ensure wo_1 is unchanged
        self.assertEqual(wo_1.name, "%s-R1" % base_name)

        # 4. Click "New Revision" on wo_2 -> creates R3
        action_3 = wo_2.action_new_revision()
        wo_3 = self.env["pr.work.order"].browse(action_3["res_id"])

        self.assertEqual(wo_3.name, "%s-R3" % base_name)
        self.assertEqual(wo_3.revision_number, 3)
        self.assertEqual(wo_3.unrevisioned_name, base_name)
        self.assertEqual(wo_3.previous_revision_id.id, wo_2.id)

        # 5. Check revision count and action_view_revisions
        self.assertEqual(wo_0.revision_count, 4)
        self.assertEqual(wo_3.revision_count, 4)

        view_action = wo_3.action_view_revisions()
        self.assertEqual(view_action["res_model"], "pr.work.order")
        all_revisions = self.env["pr.work.order"].search(view_action["domain"])
        self.assertEqual(len(all_revisions), 4)
        self.assertSetEqual(set(all_revisions.ids), {wo_0.id, wo_1.id, wo_2.id, wo_3.id})

    def test_revising_sale_order_cancels_draft_work_orders_and_allows_new_wo_from_revised_estimation(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        self.assertEqual(quotation.state, "sale")

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        self._add_estimation_line(estimation, "material", 2.0, 100.0)

        # 1. Create Work Order from estimation
        action_wo = estimation.action_create_work_order()
        wo_1 = self.env["pr.work.order"].browse(action_wo["res_id"])
        self.assertEqual(wo_1.state, "draft")
        self.assertEqual(quotation.work_order_id.id, wo_1.id)
        self.assertEqual(estimation.work_order_id.id, wo_1.id)

        # 2. Revise the Sale Order
        action_rev = quotation.action_revise_so()
        rev_est = self.env["petroraq.estimation"].browse(action_rev["res_id"])
        self.assertNotEqual(rev_est.id, estimation.id)

        # 3. Verify original draft Work Order was moved to 'cancel'
        self.assertEqual(wo_1.state, "cancel")

        # 4. Generate and confirm revised quotation
        rev_quo = rev_est._ensure_sale_order()
        self.assertFalse(rev_quo.work_order_id)
        self._prepare_confirmable_quotation(rev_quo)
        rev_quo.action_confirm()
        self.assertEqual(rev_quo.state, "sale")

        # 5. Create new Work Order from the revised estimation
        action_wo_2 = rev_est.action_create_work_order()
        wo_2 = self.env["pr.work.order"].browse(action_wo_2["res_id"])
        self.assertNotEqual(wo_2.id, wo_1.id)
        self.assertEqual(wo_2.state, "draft")
        self.assertEqual(rev_quo.work_order_id.id, wo_2.id)
        self.assertEqual(rev_est.work_order_id.id, wo_2.id)

    def test_approving_work_order_revision_cancels_other_work_orders(self):
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()
        self.assertEqual(quotation.state, "sale")

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        self._add_estimation_line(estimation, "material", 5.0, 200.0)

        # 1. Create first Work Order from estimation and approve it
        action_wo = estimation.action_create_work_order()
        wo_0 = self.env["pr.work.order"].browse(action_wo["res_id"])
        self.assertEqual(wo_0.state, "draft")
        wo_0.write({"state": "approved"})
        self.assertEqual(wo_0.state, "approved")
        self.assertEqual(quotation.work_order_id.id, wo_0.id)

        # 2. Create revision wo_1 from wo_0
        action_rev1 = wo_0.action_new_revision()
        wo_1 = self.env["pr.work.order"].browse(action_rev1["res_id"])
        self.assertEqual(wo_1.state, "draft")
        self.assertEqual(wo_0.state, "approved")

        # 3. Approve wo_1 via write({"state": "approved"})
        wo_1.write({"state": "approved"})
        self.assertEqual(wo_1.state, "approved")
        self.assertEqual(wo_0.state, "cancel")
        self.assertEqual(quotation.work_order_id.id, wo_1.id)

        # 4. Create another revision wo_2 from wo_1
        action_rev2 = wo_1.action_new_revision()
        wo_2 = self.env["pr.work.order"].browse(action_rev2["res_id"])
        self.assertEqual(wo_2.state, "draft")
        self.assertEqual(wo_1.state, "approved")

        # 5. Approve wo_2 via action_final_approve
        wo_2.state = "final_approval"
        wo_2.action_final_approve()
        self.assertEqual(wo_2.state, "approved")
        self.assertEqual(wo_1.state, "cancel")
        self.assertEqual(wo_0.state, "cancel")
        self.assertEqual(quotation.work_order_id.id, wo_2.id)

    def test_revise_so_button_groups(self):
        view = self.env.ref("petroraq_sale_workflow.view_order_form_inherit_petroraq_workflow")
        arch = view.arch
        self.assertIn('name="action_revise_so"', arch)
        self.assertIn('groups="petroraq_sale_workflow.group_sale_approval_manager,pr_work_order.custom_group_work_order_user"', arch)

    def test_sync_products_from_estimation_decimal_accuracy(self):
        product_1 = self.env["product.product"].create({
            "name": "Sync Test Product 1",
            "type": "consu",
            "standard_price": 12.345,
        })
        product_2 = self.env["product.product"].create({
            "name": "Sync Test Product 2",
            "type": "consu",
            "standard_price": 50.125,
        })
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "overhead_percent": 10.0,
            "risk_percent": 5.0,
            "profit_percent": 15.0,
        })
        estimation.line_ids.create({
            "estimation_id": estimation.id,
            "section_type": "material",
            "product_id": product_1.id,
            "quantity": 3.333,
            "unit_cost": 12.345,
        })
        estimation.line_ids.create({
            "estimation_id": estimation.id,
            "section_type": "material",
            "product_id": product_2.id,
            "quantity": 1.5,
            "unit_cost": 50.125,
        })
        self.assertTrue(estimation.total_with_profit > 0.0)

        quotation = self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "estimation_id": estimation.id,
            "state": "draft",
            "approval_state": "draft",
        })

        action = quotation.action_sync_products_from_estimation()
        self.assertEqual(action["type"], "ir.actions.client")
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(
            action["params"]["next"],
            {"type": "ir.actions.client", "tag": "reload"},
        )

        self.assertEqual(quotation.overhead_percent, 10.0)
        self.assertEqual(quotation.risk_percent, 5.0)
        self.assertEqual(quotation.profit_percent, 15.0)

        currency = quotation.currency_id or quotation.company_id.currency_id
        est_total = currency.round(estimation.total_with_profit)
        so_untaxed = currency.round(quotation.amount_untaxed)
        self.assertEqual(float_compare(est_total, so_untaxed, precision_rounding=currency.rounding), 0)

        costing_totals = quotation._costing_compute_totals()
        self.assertEqual(
            float_compare(costing_totals["grand_no_vat"], est_total, precision_rounding=currency.rounding),
            0,
        )

    def test_sync_products_from_estimation_diff_absorption_with_multi_qty(self):
        product = self.env["product.product"].create({
            "name": "Sync Multi Qty Product",
            "type": "consu",
            "standard_price": 100.0,
        })
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "overhead_percent": 10.0,
            "risk_percent": 5.0,
            "profit_percent": 15.0,
        })
        estimation.line_ids.create({
            "estimation_id": estimation.id,
            "section_type": "material",
            "product_id": product.id,
            "quantity": 3.0,
            "unit_cost": 100.0,
        })
        estimation.line_ids.create({
            "estimation_id": estimation.id,
            "section_type": "material",
            "product_id": product.id,
            "quantity": 7.0,
            "unit_cost": 100.0,
        })

        quotation = self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "estimation_id": estimation.id,
            "state": "draft",
            "approval_state": "draft",
        })
        action = quotation.action_sync_products_from_estimation()
        self.assertEqual(action["type"], "ir.actions.client")
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(
            action["params"]["next"],
            {"type": "ir.actions.client", "tag": "reload"},
        )

        currency = quotation.currency_id or quotation.company_id.currency_id
        est_total = currency.round(estimation.total_with_profit)
        so_untaxed = currency.round(quotation.amount_untaxed)
        self.assertEqual(float_compare(est_total, so_untaxed, precision_rounding=currency.rounding), 0)
        self.assertEqual(float_compare(est_total, quotation.amount_to_invoice, precision_rounding=currency.rounding), 0)

    def test_partial_delivery_carryover_delta_and_floor_guard(self):
        storable = self.env["product.product"].create({
            "name": "Storable Revision Product",
            "detailed_type": "product",
            "list_price": 100.0,
            "standard_price": 50.0,
        })
        quotation = self._prepare_confirmable_quotation()
        quotation.order_line[0].with_context(skip_confirmation_approval_reset=True).write({
            "product_id": storable.id,
            "name": storable.display_name,
            "product_uom_qty": 10.0,
        })
        quotation.action_confirm()

        # Deliver 4 units, leaving a backorder for 6 units
        picking = quotation.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))[:1]
        self.assertTrue(picking)
        for move in picking.move_ids:
            move.quantity = 4.0
        res = picking.button_validate()
        if isinstance(res, dict) and res.get("res_model") == "stock.backorder.confirmation":
            self.env["stock.backorder.confirmation"].with_context(res.get("context", {})).create({}).process()
        open_bo = quotation.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))
        self.assertEqual(len(open_bo), 1)
        self.assertEqual(sum(open_bo.move_ids.mapped("product_uom_qty")), 6.0)

        # Direct Trading SO revision
        rev_action = quotation.action_revise_so()
        revised_sq = self.env["sale.order"].browse(rev_action["res_id"])
        revised_sq.with_context(skip_confirmation_approval_reset=True).write({
            "approval_state": "approved",
            "confirmation_approval_state": "approved",
            "customer_po_attachment_ids": [(6, 0, quotation.customer_po_attachment_ids.ids)],
        })

        # Reducing qty below delivered (4) must raise ValidationError
        revised_sq.order_line[0].with_context(skip_confirmation_approval_reset=True).write({"product_uom_qty": 3.0})
        with self.assertRaises(ValidationError):
            revised_sq.action_confirm()

        # Increasing qty to 12 must cancel old open backorder (6), carry over done (4), and create new open picking for 8
        revised_sq.order_line.filtered(lambda l: not l.display_type and l.product_id)[0].with_context(
            skip_confirmation_approval_reset=True
        ).write({"product_uom_qty": 12.0})
        revised_sq.action_confirm()

        self.assertEqual(open_bo.state, "cancel")
        self.assertEqual(revised_sq.order_line[0].qty_delivered, 4.0)
        new_open = revised_sq.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))
        self.assertEqual(len(new_open), 1)
        self.assertEqual(sum(new_open.move_ids.mapped("product_uom_qty")), 8.0)

    def test_confirmed_so_revision_spawns_wo_revision_and_transfers_bucket(self):
        quotation = self._prepare_confirmable_quotation()
        construction_term = self.env.ref("petroraq_sale_workflow.payment_term_15_days")
        proj_att = self.env["ir.attachment"].create({
            "name": "project_doc.pdf",
            "datas": "JVBERi0xLjQK",
            "mimetype": "application/pdf",
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "inquiry_type": "construction",
            "payment_term_id": construction_term.id,
            "project_attachment_ids": [(6, 0, [proj_att.id])],
        })
        self.env["sale.order.line"].with_context(skip_confirmation_approval_reset=True).create({
            "order_id": quotation.id,
            "display_type": "line_section",
            "name": "Material",
            "sequence": 1,
        })
        prod_line = quotation.order_line.filtered(lambda l: not l.display_type and l.product_id)[0]
        prod_line.product_id.write({"standard_price": 50.0})
        prod_line.with_context(skip_confirmation_approval_reset=True).write({
            "sequence": 10,
            "product_uom_qty": 10.0,
            "cost_price_unit": 50.0,
        })
        quotation.invalidate_recordset(["order_line"])
        quotation.action_confirm()

        wo_action = quotation.action_create_work_order()
        wo = self.env["pr.work.order"].browse(wo_action["res_id"])
        wo.boq_line_ids.filtered(lambda l: l.product_id).write({"unit_cost": 50.0})
        wo.write({"state": "approved"})
        wo._ensure_project_expense_bucket(sync_budget=True)
        bucket = wo.expense_bucket_id
        bucket.sudo().write({"state": "validate"})
        cc = wo.cost_center_ids[:1].analytic_account_id

        # Create an approved PR for 4 units on WO-001
        pr1 = self.env["purchase.requisition"].create({
            "pr_type": "pr",
            "expense_bucket_id": bucket.id,
            "expense_scope": "project",
            "line_ids": [(0, 0, {
                "description": prod_line.product_id.id,
                "cost_center_id": cc.id,
                "quantity": 4.0,
                "unit": prod_line.product_id.uom_id.name,
                "unit_price": prod_line.cost_price_unit or 10.0,
            })],
        })
        pr1.write({"approval": "approved"})

        # Revise SO to 12 units
        rev_action = quotation.action_revise_so()
        revised_sq = self.env["sale.order"].browse(rev_action["res_id"])
        self._prepare_confirmable_quotation(revised_sq)
        revised_sq.order_line.filtered(lambda l: not l.display_type and l.product_id)[0].with_context(
            skip_confirmation_approval_reset=True
        ).write({"product_uom_qty": 12.0})
        revised_sq.action_confirm()

        # Draft WO-R1 should be auto-created and linked to revised_sq
        wo_r1 = revised_sq.work_order_id
        self.assertTrue(wo_r1)
        self.assertNotEqual(wo_r1.id, wo.id)
        self.assertEqual(wo_r1.state, "draft")
        self.assertEqual(wo_r1.previous_revision_id, wo)

        # Approve WO-R1 -> bucket & PR1 transfer to WO-R1 and WO-001 is cancelled
        wo_r1.write({"state": "final_approval"})
        wo_r1.action_final_approve()

        self.assertEqual(wo.state, "cancel")
        self.assertFalse(wo.expense_bucket_id)
        self.assertEqual(wo_r1.expense_bucket_id, bucket)
        self.assertEqual(bucket.work_order_id, wo_r1)
        self.assertEqual(pr1.expense_bucket_id, bucket)

    def test_confirmed_so_revision_with_estimation_populates_wo_from_estimation(self):
        quotation = self._prepare_confirmable_quotation()
        construction_term = self.env.ref("petroraq_sale_workflow.payment_term_15_days")
        proj_att = self.env["ir.attachment"].create({
            "name": "project_doc.pdf",
            "datas": "JVBERi0xLjQK",
            "mimetype": "application/pdf",
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "inquiry_type": "construction",
            "payment_term_id": construction_term.id,
            "project_attachment_ids": [(6, 0, [proj_att.id])],
        })
        quotation.action_confirm()
        self.assertEqual(quotation.state, "sale")

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
            "overhead_percent": 10.0,
            "risk_percent": 2.0,
            "profit_percent": 12.0,
        })
        product = quotation.order_line.filtered(lambda l: l.product_id)[:1].product_id
        self.env["petroraq.estimation.line"].with_context(allow_estimation_write=True).create([
            {
                "estimation_id": estimation.id,
                "section_type": "material",
                "product_id": product.id,
                "quantity": 2.0,
                "unit_cost": 100.0,
            },
            {
                "estimation_id": estimation.id,
                "section_type": "labor",
                "product_id": product.id,
                "quantity_hours": 5.0,
                "unit_cost": 40.0,
            },
        ])

        project = self.env["project.project"].create({
            "name": "Estimation Test Project",
            "partner_id": self.partner.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
            "project_id": project.id,
        })
        wo_action = estimation.action_create_work_order()
        wo_0 = self.env["pr.work.order"].browse(wo_action["res_id"])
        wo_0.write({"state": "approved"})
        orig_cc_by_section = {
            cc.section_name: cc.analytic_account_id.id
            for cc in wo_0.cost_center_ids
        }

        # Revise confirmed SO -> creates revised Estimation
        quotation.action_revise_so()
        rev_est = estimation.current_revision_id
        self.assertTrue(rev_est)
        rev_est.write({
            "overhead_percent": 12.0,
            "risk_percent": 3.0,
            "profit_percent": 15.0,
        })
        mat_line = rev_est.line_ids.filtered(lambda l: l.section_type == "material")[:1]
        mat_line.write({"quantity": 4.0})
        self.env["petroraq.estimation.line"].create({
            "estimation_id": rev_est.id,
            "section_type": "equipment",
            "product_id": product.id,
            "quantity_hours": 3.0,
            "unit_cost": 200.0,
        })

        rev_quo = rev_est._ensure_sale_order()
        self._prepare_confirmable_quotation(rev_quo)
        rev_quo.action_confirm()

        wo_r1 = rev_quo.work_order_id
        self.assertTrue(wo_r1)
        self.assertNotEqual(wo_r1.id, wo_0.id)
        self.assertEqual(wo_r1.state, "draft")
        self.assertEqual(wo_r1.previous_revision_id, wo_0)
        self.assertEqual(rev_est.work_order_id, wo_r1)

        # Percentages copied from revised Estimation
        self.assertEqual(wo_r1.overhead_percent, 12.0)
        self.assertEqual(wo_r1.risk_percent, 3.0)
        self.assertEqual(wo_r1.profit_percent, 15.0)

        # BOQ lines must come from Estimation (not SO)
        prod_boq_lines = wo_r1.boq_line_ids.filtered(lambda l: l.display_type == "product")
        self.assertEqual(len(prod_boq_lines), len(rev_est.line_ids))
        self.assertTrue(all(l.estimation_line_id for l in prod_boq_lines))
        self.assertTrue(all(not l.sale_order_line_id for l in prod_boq_lines))
        mat_boq = prod_boq_lines.filtered(lambda l: l.section_name == "Material")
        self.assertEqual(mat_boq.qty, 4.0)
        self.assertEqual(mat_boq.unit_cost, 100.0)

        # Cost centers must match Estimation sections and reuse existing analytic accounts
        rev_cc_by_section = {
            cc.section_name: cc.analytic_account_id.id
            for cc in wo_r1.cost_center_ids
        }
        self.assertSetEqual(set(rev_cc_by_section.keys()), {"Material", "Labor", "Equipment"})
        self.assertEqual(rev_cc_by_section["Material"], orig_cc_by_section["Material"])
        self.assertEqual(rev_cc_by_section["Labor"], orig_cc_by_section["Labor"])

    def test_confirmed_so_revision_r2_without_so_prefix_in_name(self):
        quotation = self._prepare_confirmable_quotation()
        proj_att = self.env["ir.attachment"].create({
            "name": "r2_doc.pdf",
            "datas": "JVBERi0xLjQK",
            "mimetype": "application/pdf",
        })
        construction_term = self.env.ref("petroraq_sale_workflow.payment_term_15_days")
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "inquiry_type": "construction",
            "payment_term_id": construction_term.id,
            "project_attachment_ids": [(6, 0, [proj_att.id])],
        })
        quotation.action_confirm()
        quotation.write({"name": "S00032", "unrevisioned_name": "S00032", "revision_number": 0})

        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
        })
        product = quotation.order_line.filtered(lambda l: l.product_id)[:1].product_id
        self.env["petroraq.estimation.line"].with_context(allow_estimation_write=True).create({
            "estimation_id": estimation.id,
            "section_type": "material",
            "product_id": product.id,
            "quantity": 2.0,
            "unit_cost": 100.0,
        })

        # First revision -> S00032-R1
        quotation.action_revise_so()
        rev1_est = estimation.current_revision_id
        rev1_quo = rev1_est._ensure_sale_order()
        self._prepare_confirmable_quotation(rev1_quo)
        rev1_quo.action_confirm()
        self.assertEqual(rev1_quo.name, "S00032-R1")
        self.assertEqual(rev1_quo.revision_number, 1)

        # Second revision -> S00032-R2 (must not collide with revision_number=1)
        rev1_quo.action_revise_so()
        rev2_est = rev1_est.current_revision_id
        rev2_quo = rev2_est._ensure_sale_order()
        self._prepare_confirmable_quotation(rev2_quo)
        rev2_quo.action_confirm()
        self.assertEqual(rev2_quo.name, "S00032-R2")
        self.assertEqual(rev2_quo.revision_number, 2)

    def test_has_previous_work_order_button_toggle(self):
        view = self.env.ref("petroraq_sale_workflow.view_petroraq_estimation_form")
        self.assertIn('string="Create Work Order"', view.arch)
        self.assertIn('string="Revise WO"', view.arch)
        self.assertIn("has_previous_work_order", view.arch)

        quotation = self._prepare_confirmable_quotation()
        construction_term = self.env.ref("petroraq_sale_workflow.payment_term_15_days")
        proj_att = self.env["ir.attachment"].create({
            "name": "wo_toggle_doc.pdf",
            "datas": "JVBERi0xLjQK",
            "mimetype": "application/pdf",
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "inquiry_type": "construction",
            "payment_term_id": construction_term.id,
            "project_attachment_ids": [(6, 0, [proj_att.id])],
        })
        quotation.action_confirm()

        project = self.env["project.project"].create({
            "name": "WO Toggle Test Project",
            "partner_id": self.partner.id,
        })
        estimation = self.env["petroraq.estimation"].create({
            "partner_id": self.partner.id,
            "sale_order_id": quotation.id,
        })
        product = quotation.order_line.filtered(lambda l: l.product_id)[:1].product_id
        self.env["petroraq.estimation.line"].with_context(allow_estimation_write=True).create({
            "estimation_id": estimation.id,
            "section_type": "material",
            "product_id": product.id,
            "quantity": 2.0,
            "unit_cost": 100.0,
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "estimation_id": estimation.id,
            "project_id": project.id,
        })
        self.assertFalse(estimation.has_previous_work_order)

        # Create draft WO on initial estimation
        wo_action = estimation.action_create_work_order()
        wo_0 = self.env["pr.work.order"].browse(wo_action["res_id"])
        self.assertEqual(wo_0.state, "draft")

        # Revise SO/Estimation -> cancels draft WO-0, revised estimation has no WO yet
        quotation.action_revise_so()
        rev_est = estimation.current_revision_id
        self.assertEqual(wo_0.state, "cancel")
        self.assertFalse(rev_est.work_order_id)
        self.assertTrue(rev_est.has_previous_work_order)

    def test_so_revision_preserves_milestones_on_previous_order(self):
        service_product = self.env["product.product"].create({
            "name": "Milestone Service",
            "type": "service",
            "invoice_policy": "delivery",
            "service_type": "milestones",
            "service_tracking": "project_only",
            "list_price": 100.0,
        })
        quotation = self._prepare_confirmable_quotation()
        quotation.order_line.unlink()
        line = self.env["sale.order.line"].create({
            "order_id": quotation.id,
            "product_id": service_product.id,
            "product_uom_qty": 10.0,
            "price_unit": 100.0,
        })
        quotation.action_confirm()
        project = quotation.project_id
        self.assertTrue(project)

        ms_reached = self.env["project.milestone"].create({
            "name": "Phase 1 (50%)",
            "project_id": project.id,
            "sale_line_id": line.id,
            "quantity_percentage": 0.5,
            "is_reached": True,
        })
        ms_pending = self.env["project.milestone"].create({
            "name": "Phase 2 (50%)",
            "project_id": project.id,
            "sale_line_id": line.id,
            "quantity_percentage": 0.5,
            "is_reached": False,
        })
        task = self.env["project.task"].create({
            "name": "Milestone Task",
            "project_id": project.id,
            "sale_line_id": line.id,
            "sale_order_id": quotation.id,
            "milestone_id": ms_reached.id,
        })

        # Create direct revision, increase qty to 20.0, and confirm
        rev_action = quotation._create_direct_quotation_revision()
        rev_quo = self.env["sale.order"].browse(rev_action["res_id"])
        rev_quo.order_line[0].write({"product_uom_qty": 20.0})
        self._prepare_confirmable_quotation(rev_quo)
        rev_quo.action_confirm()

        # Previous SO must still keep its original milestones
        old_milestones = self.env["project.milestone"].search([("sale_line_id", "=", line.id)])
        self.assertSetEqual(set(old_milestones.ids), {ms_reached.id, ms_pending.id})

        # New SO revision must have copied milestones with preserved delivered qty (5.0 / 20.0 = 0.25)
        new_line = rev_quo.order_line.filtered(lambda l: not l.display_type and not l.is_downpayment)[:1]
        new_milestones = self.env["project.milestone"].search([("sale_line_id", "=", new_line.id)])
        self.assertEqual(len(new_milestones), 2)
        new_reached = new_milestones.filtered("is_reached")
        self.assertEqual(len(new_reached), 1)
        self.assertAlmostEqual(new_reached.quantity_percentage, 0.25)
        self.assertEqual(task.milestone_id, new_reached)

    def test_invoiced_so_revision_skips_auto_work_order_creation(self):
        """Confirming a revision of a partially/fully invoiced SO must not
        auto-create a Work Order revision."""
        quotation = self._prepare_confirmable_quotation()
        quotation.action_confirm()

        wo = self.env["pr.work.order"].create({
            "name": "WO-TEST-INV-REV",
            "sale_order_id": quotation.id,
            "partner_id": self.partner.id,
            "state": "approved",
        })
        quotation.with_context(skip_confirmation_approval_reset=True).write({
            "work_order_id": wo.id,
        })

        invoice = quotation._create_invoices()
        invoice.action_post()

        rev_action = quotation._create_direct_quotation_revision()
        rev_quo = self.env["sale.order"].browse(rev_action["res_id"])
        rev_quo.order_line[0].write({"product_uom_qty": 20.0})
        self._prepare_confirmable_quotation(rev_quo)
        rev_quo.action_confirm()

        self.assertFalse(rev_quo.work_order_id)
        self.assertEqual(
            self.env["pr.work.order"].search_count([("previous_revision_id", "=", wo.id)]),
            0,
        )











