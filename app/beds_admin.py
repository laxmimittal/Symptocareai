# symptocare/app/beds_admin.py
from flask import render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user
from sqlalchemy import text
from . import db
from .admin import admin  # use your existing admin blueprint

def admin_required():
    if getattr(current_user, "role", None) != "admin":
        abort(403)

@admin.route("/bed/requests")
@login_required
def admin_bed_requests():
    admin_required()
    rows = db.session.execute(text("""
        SELECT br.id, br.status, br.created_at,
               u.username AS patient_name, duser.username AS doctor_name, br.reason
        FROM bed_requests br
        JOIN patients p ON p.id = br.patient_id
        JOIN users u ON u.id = p.user_id
        JOIN doctors d ON d.id = br.doctor_id
        JOIN users duser ON duser.id = d.user_id
        ORDER BY br.created_at DESC
    """)).fetchall()
    return render_template("admin_bed_requests.html", requests=rows)

@admin.route("/bed/requests/<int:req_id>/assign", methods=["GET","POST"])
@login_required
def admin_assign_bed(req_id):
    admin_required()
    br = db.session.execute(text("SELECT * FROM bed_requests WHERE id=:id"), {"id": req_id}).fetchone()
    if not br:
        abort(404)

    beds = db.session.execute(text("""
        SELECT b.id, b.ward_id, b.bed_no
        FROM beds b WHERE b.status='available'
        ORDER BY b.ward_id, LPAD(b.bed_no,5,'0')
    """)).fetchall()

    if request.method == "POST":
        bed_id = request.form.get("bed_id", type=int)
        if not bed_id:
            flash("Please select a bed.", "warning")
            return redirect(url_for("admin.admin_assign_bed", req_id=req_id))
        try:
            db.session.execute(text("""
                UPDATE beds SET status='occupied', patient_id=:pid
                WHERE id=:bid AND status='available'
            """), {"pid": br.patient_id, "bid": bed_id})
            db.session.execute(text("UPDATE bed_requests SET status='approved' WHERE id=:id"), {"id": req_id})
            db.session.commit()
            flash("Bed assigned and request approved.", "success")
            return redirect(url_for("admin.admin_bed_requests"))
        except Exception as e:
            db.session.rollback()
            flash(f"Failed to assign bed: {e}", "danger")

    return render_template("admin_assign_bed.html", req=br, beds=beds)

@admin.route("/bed/requests/<int:req_id>/reject", methods=["POST"])
@login_required
def admin_reject_bed(req_id):
    admin_required()
    try:
        db.session.execute(text("UPDATE bed_requests SET status='rejected' WHERE id=:id"), {"id": req_id})
        db.session.commit()
        flash("Request rejected.", "info")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to reject request: {e}", "danger")
    return redirect(url_for("admin.admin_bed_requests"))
