from flask import Blueprint, jsonify

from app.auth import login_required
from app.models import get_invoice

bp = Blueprint("invoices", __name__)


@bp.get("/invoices/<int:invoice_id>")
@login_required
def show_invoice(invoice_id: int):
    return jsonify(get_invoice(invoice_id).to_dict())


@bp.get("/invoices/<int:invoice_id>/pdf")
def invoice_pdf(invoice_id: int):
    return get_invoice(invoice_id).render_pdf()
