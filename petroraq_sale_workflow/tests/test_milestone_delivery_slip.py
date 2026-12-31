# -*- coding: utf-8 -*-

from datetime import date
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestMilestoneDeliverySlip(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({
            "name": "Test Milestone Client",
            "phone": "+966500000000",
        })
        cls.product = cls.env["product.product"].create({
            "name": "Engineering Supervision Service",
            "default_code": "ENG-SUP-01",
            "type": "service",
            "invoice_policy": "order",
            "service_policy": "delivered_milestones",
            "service_tracking": "project_only",
            "list_price": 1000.0,
        })
        cls.project = cls.env["project.project"].create({
            "name": "Milestone Slip Test Project",
            "allow_milestones": True,
        })
        cls.payment_term = cls.env["account.payment.term"].create({
            "name": "Milestone Test Term",
            "petroraq_selectable": True,
            "is_trading_term": False,
            "line_ids": [(0, 0, {"value": "percent", "value_amount": 100.0, "nb_days": 30})],
        })
        cls.sale_order = cls.env["sale.order"].create({
            "partner_id": cls.partner.id,
            "po_number": "PO-MS-2026-01",
            "po_date": date(2026, 12, 1),
            "payment_term_id": cls.payment_term.id,
            "order_line": [
                (0, 0, {
                    "product_id": cls.product.id,
                    "name": "Original SO Line Description",
                    "product_uom_qty": 10.0,
                    "price_unit": 1000.0,
                    "project_id": cls.project.id,
                }),
            ],
        })
        cls.sale_line = cls.sale_order.order_line[0]
        cls.milestone_1 = cls.env["project.milestone"].create({
            "name": "Milestone 1 - Kickoff",
            "project_id": cls.project.id,
            "sale_line_id": cls.sale_line.id,
            "deadline": date(2026, 12, 15),
            "quantity_percentage": 0.4,
            "product_uom_qty": 4.0,
        })
        cls.milestone_2 = cls.env["project.milestone"].create({
            "name": "Milestone 2 - Final Handover",
            "project_id": cls.project.id,
            "sale_line_id": cls.sale_line.id,
            "deadline": date(2026, 12, 30),
            "quantity_percentage": 0.6,
            "product_uom_qty": 6.0,
        })

    def test_wizard_temp_edit_and_report_render(self):
        action = (self.milestone_1 | self.milestone_2).action_open_delivery_slip_wizard()
        self.assertEqual(action["res_model"], "project.milestone.delivery.wizard")

        wizard = self.env["project.milestone.delivery.wizard"].with_context(
            **action["context"]
        ).create({})

        self.assertEqual(wizard.sale_order_id, self.sale_order)
        self.assertEqual(wizard.partner_id, self.partner)
        self.assertEqual(wizard.po_number, "PO-MS-2026-01")
        self.assertEqual(len(wizard.line_ids), 2)
        self.assertEqual(wizard.line_ids[0].description, "Original SO Line Description")
        self.assertAlmostEqual(wizard.line_ids[0].quantity_percentage, 40.0)
        self.assertAlmostEqual(wizard.line_ids[0].delivered_qty, 4.0)

        # Edit description temporarily in the wizard
        wizard.line_ids[0].description = "Custom Printed Description - Phase 1"
        wizard.line_ids[1].description = "Custom Printed Description - Phase 2"

        # Original Milestone and Sale Order Line must remain unchanged
        self.assertEqual(self.milestone_1.name, "Milestone 1 - Kickoff")
        self.assertEqual(self.milestone_2.name, "Milestone 2 - Final Handover")
        self.assertEqual(self.sale_line.name, "Original SO Line Description")

        # Verify report action and rendered HTML content
        report_action = wizard.action_print_delivery_slip()
        self.assertEqual(
            report_action["report_name"],
            "petroraq_sale_workflow.report_milestone_delivery_slip",
        )
        html_bytes, _ = self.env["ir.actions.report"]._render_qweb_html(
            "petroraq_sale_workflow.report_milestone_delivery_slip",
            [wizard.id],
        )
        html = html_bytes.decode("utf-8")
        self.assertIn("Milestone Delivery Note #", html)
        self.assertIn(self.sale_order.name, html)
        self.assertIn("PO-MS-2026-01", html)
        self.assertIn("ENG-SUP-01", html)
        self.assertIn("Custom Printed Description - Phase 1", html)
        self.assertIn("Custom Printed Description - Phase 2", html)
        self.assertNotIn("Original SO Line Description", html)
        self.assertIn("Completed Work (%)", html)
        self.assertNotIn("<strong>Delivered</strong>", html)
        self.assertIn("40%", html)
        self.assertIn("60%", html)
        self.assertIn("Received By", html)
        self.assertIn("جميع البنود والكميات المذكورة أعلاه تم استلامها بحالة جيدة", html)
