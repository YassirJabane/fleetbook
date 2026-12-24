import csv
import io
from datetime import date, datetime
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.accounting import AccountingEntry
from app.models.budget import Budget
from app.models.enums import CostStatus, LedgerEntryType, RefuelStatus, SegmentStatus, TripStatus, TripType
from app.models.refuel import Refuel
from app.models.system import AppSetting
from app.models.trip import Trip, TripPassenger, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle
from app.services import accounting_engine, budget_engine, convoy_engine, fuel_engine, rental_engine
from app.utils.money import ZERO, D, quantize_eur, quantize_liters
from app.utils.time import format_it_date, format_it_dt, now_rome, to_rome


_LEDGER_TYPE_LABELS = {
    "FUEL_ADVANCE": "Anticipo pieno",
    "PERSONAL_CONSUMPTION": "Consumo Svago",
    "WORK_CONSUMPTION": "Consumo Lavoro (Ente)",
    "REIMBURSEMENT": "Rimborso ente",
    "SETTLEMENT_OUT": "Paregg. inviato",
    "SETTLEMENT_IN": "Paregg. ricevuto",
    "COMMON_FUND_DEPOSIT": "Cassa comune",
    "REVERSAL": "Storno",
}


def _get_header_config(db: Session) -> tuple[str, str]:
    settings = get_settings()
    org = db.get(AppSetting, "org_name")
    proj = db.get(AppSetting, "project_name")
    return (
        org.value if org else settings.org_name,
        proj.value if proj else settings.project_name,
    )


def query_trips_report_rows(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    vehicle_id: int | None = None,
    include_chain: bool = True,
    user_id: int | None = None,
    driver_id: int | None = None,
    trip_type: TripType | None = None,
    destination: str | None = None,
    budget_id: int | None = None,
) -> list[dict[str, Any]]:
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    vehicles_map = {v.id: v for v in db.scalars(select(Vehicle))}

    stmt = (
        select(TripSegment, Trip)
        .join(Trip, TripSegment.trip_id == Trip.id)
        .where(Trip.status != TripStatus.CANCELLED, TripSegment.status != SegmentStatus.CANCELLED)
        .order_by(TripSegment.started_at.desc(), TripSegment.id.desc())
    )
    rank: dict[int, int] = {}
    if vehicle_id is not None:
        target_vids = (
            rental_engine.get_vehicle_predecessor_chain_ids(db, vehicle_id)
            if include_chain
            else [vehicle_id]
        )
        rank = {vid: idx for idx, vid in enumerate(target_vids)}
        stmt = stmt.where(TripSegment.vehicle_id.in_(target_vids))
    if driver_id is not None:
        stmt = stmt.where(TripSegment.driver_id == driver_id)
    if trip_type is not None:
        stmt = stmt.where(TripSegment.trip_type == trip_type)
    if destination:
        stmt = stmt.where(TripSegment.destination.ilike(f"%{destination.strip()}%"))
    if budget_id is not None:
        stmt = stmt.where(TripSegment.budget_id == budget_id)

    rows_raw = db.execute(stmt).all()
    if vehicle_id is not None:
        rows_raw.sort(
            key=lambda item: (
                rank.get(item[0].vehicle_id, 0),
                item[0].start_odometer,
                item[0].end_odometer if item[0].end_odometer is not None else item[0].start_odometer,
                item[0].id,
            ),
            reverse=True,
        )
    else:
        rows_raw.sort(
            key=lambda item: (
                (to_rome(item[0].started_at).date() if to_rome(item[0].started_at) else date.min),
                item[0].start_odometer,
                item[0].end_odometer if item[0].end_odometer is not None else item[0].start_odometer,
                item[0].id,
            ),
            reverse=True,
        )
    convoy_ids = [seg.convoy_id for seg, _ in rows_raw if seg.convoy_id is not None]
    convoy_map = convoy_engine.get_convoy_summary_map(db, convoy_ids, users_map=users_map) if convoy_ids else {}

    rows: list[dict[str, Any]] = []
    for seg, trip in rows_raw:
        seg_dt = to_rome(seg.started_at)
        if date_from and seg_dt and seg_dt < to_rome(date_from):
            continue
        if date_to and seg_dt and seg_dt > to_rome(date_to):
            continue

        pax_ids = list(db.scalars(select(TripPassenger.user_id).where(TripPassenger.segment_id == seg.id)))
        if user_id is not None and seg.driver_id != user_id and user_id not in pax_ids:
            continue

        v = vehicles_map.get(seg.vehicle_id)
        driver_name = users_map.get(seg.driver_id, "Non attribuito") if seg.driver_id else "Non attribuito"
        pax_names = ", ".join(users_map.get(pid, f"#{pid}") for pid in pax_ids) or "-"

        if seg.cost_status == CostStatus.CONSOLIDATED and seg.total_cost is not None:
            cost_display = f"{quantize_eur(seg.total_cost):.2f} € (Definitivo)"
            cost_num = float(quantize_eur(seg.total_cost))
        elif seg.estimated_cost is not None:
            cost_display = f"{quantize_eur(seg.estimated_cost):.2f} € (Provvisorio)"
            cost_num = float(quantize_eur(seg.estimated_cost))
        else:
            cost_display = "In attesa pieno" if seg.cost_status == CostStatus.PROVISIONAL else "Anomalia"
            cost_num = 0.0

        cinfo = convoy_map.get(seg.convoy_id) if seg.convoy_id is not None else None
        convoy_label = (
            f"{cinfo['name']} ({cinfo['vehicles_count']} auto, {cinfo['participants_count']} pers.)"
            if cinfo
            else "-"
        )

        rows.append(
            {
                "trip_id": trip.id,
                "trip_number": trip.trip_number,
                "segment_id": seg.id,
                "segment_index": seg.segment_index,
                "data": format_it_dt(seg.started_at),
                "veicolo": v.name if v else f"#{seg.vehicle_id}",
                "targa": v.plate if v else "-",
                "guidatore": driver_name,
                "passeggeri": pax_names,
                "partenza": seg.origin,
                "destinazione": seg.destination,
                "km_iniziali": seg.start_odometer,
                "km_finali": seg.end_odometer if seg.end_odometer is not None else "-",
                "km_percorsi": seg.distance_km if seg.distance_km is not None else 0,
                "tipologia": seg.trip_type.value,
                "convoglio": convoy_label,
                "stato_costo": seg.cost_status.value,
                "costo": cost_display,
                "costo_valore": cost_num,
            }
        )
    return rows

def query_fuel_report_rows(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    vehicle_id: int | None = None,
    include_chain: bool = True,
    budget_id: int | None = None,
) -> list[dict[str, Any]]:
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    vehicles_map = {v.id: v for v in db.scalars(select(Vehicle))}

    stmt = (
        select(Refuel)
        .where(Refuel.status == RefuelStatus.ACTIVE)
        .order_by(Refuel.refuel_date.desc(), Refuel.id.desc())
    )
    rank: dict[int, int] = {}
    if vehicle_id is not None:
        target_vids = (
            rental_engine.get_vehicle_predecessor_chain_ids(db, vehicle_id)
            if include_chain
            else [vehicle_id]
        )
        rank = {vid: idx for idx, vid in enumerate(target_vids)}
        stmt = stmt.where(Refuel.vehicle_id.in_(target_vids))
    if budget_id is not None:
        stmt = stmt.where(Refuel.budget_id == budget_id)

    refuels_list = list(db.scalars(stmt))
    if vehicle_id is not None:
        refuels_list.sort(
            key=lambda r: (
                rank.get(r.vehicle_id, 0),
                r.odometer,
                r.refuel_date,
                r.id,
            ),
            reverse=True,
        )
    vids = sorted({r.vehicle_id for r in refuels_list})
    delta_map: dict[int, int | None] = {}
    if vids:
        all_active = list(
            db.scalars(
                select(Refuel)
                .where(Refuel.vehicle_id.in_(vids), Refuel.status == RefuelStatus.ACTIVE)
                .order_by(Refuel.vehicle_id.asc(), Refuel.odometer.asc(), Refuel.refuel_date.asc(), Refuel.id.asc())
            )
        )
        prev_by_vid: dict[int, Refuel] = {}
        for ar in all_active:
            prev_r = prev_by_vid.get(ar.vehicle_id)
            if prev_r is None:
                v_obj = vehicles_map.get(ar.vehicle_id)
                if v_obj and v_obj.rental_start_odometer is not None and v_obj.rental_start_odometer < ar.odometer:
                    delta_map[ar.id] = ar.odometer - v_obj.rental_start_odometer
                else:
                    delta_map[ar.id] = None
            else:
                diff = ar.odometer - prev_r.odometer
                delta_map[ar.id] = diff if diff >= 0 else None
            prev_by_vid[ar.vehicle_id] = ar

    entity_credits = fuel_engine.compute_refuels_entity_credits(db, refuels_list, users_map=users_map)
    rows: list[dict[str, Any]] = []
    for r in refuels_list:
        rdt = to_rome(r.refuel_date)
        if date_from and rdt and rdt < to_rome(date_from):
            continue
        if date_to and rdt and rdt > to_rome(date_to):
            continue
        v = vehicles_map.get(r.vehicle_id)
        orig_curr = r.original_currency or "EUR"
        orig_amt = quantize_eur(r.original_amount if r.original_amount is not None else r.amount_eur)
        km_delta = delta_map.get(r.id)
        ent_cred = entity_credits.get(r.id)
        rows.append(
            {
                "refuel_id": r.id,
                "data": format_it_dt(r.refuel_date),
                "veicolo": v.name if v else f"#{r.vehicle_id}",
                "targa": v.plate if v else "-",
                "pagatore": users_map.get(r.payer_id, f"#{r.payer_id}"),
                "chilometraggio": r.odometer,
                "km_dal_precedente": str(km_delta) if km_delta is not None else "-",
                "litri": f"{D(r.liters):.3f}",
                "importo": f"{quantize_eur(r.amount_eur):.2f}",
                "valuta_originale": orig_curr,
                "importo_originale": f"{orig_amt:.2f}",
                "prezzo_litro": f"{D(r.price_per_liter):.4f}",
                "tipologia": "Pieno completo" if r.refuel_type.value == "FULL" else "Parziale",
                "rif_foto": f"media#{r.receipt_photo_id}" if r.receipt_photo_id else "-",
                "quota_ente": f"{ent_cred:.2f}" if ent_cred is not None else "-",
            }
        )
    return rows

def query_accounting_report_rows(db: Session, *, budget_id: int | None = None) -> list[dict[str, Any]]:
    summary = accounting_engine.get_group_balance_summary(db, budget_id=budget_id)
    rows: list[dict[str, Any]] = []
    for u in summary["users"]:
        rows.append(
            {
                "utente": u["full_name"],
                "email": u["email"] or "-",
                "anticipi": f"{u['fuel_advances']:.2f}",
                "consumi_personali": f"{u['personal_consumed']:.2f}",
                "consumi_lavoro": f"{u['work_consumed']:.2f}",
                "rimborsi": f"{u['reimbursements_received']:.2f}",
                "pagamenti_inviati": f"{u['settlements_paid']:.2f}",
                "pagamenti_ricevuti": f"{u['settlements_received']:.2f}",
                "cassa_comune": f"{u['common_fund_deposits']:.2f}",
                "saldo_netto": f"{u['net_balance']:.2f}",
            }
        )
    return rows


def query_statement_report(
    db: Session,
    *,
    user_id: int | None = None,
    budget_id: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict[str, Any]:
    """
    Costruisce l'Estratto Conto cronologico con Dare, Avere e Saldo Progressivo:
    - se budget_id è valorizzato: estratto conto del budget/gruppo (chiusura == remaining_eur)
    - se user_id è valorizzato: estratto conto personale del volontario (chiusura == net_balance)
    - altrimenti: estratto conto generale di tutti i movimenti del gruppo
    """
    df = to_rome(date_from)
    dt_to = to_rome(date_to)
    rows: list[dict[str, Any]] = []
    opening_balance = ZERO
    total_in = ZERO
    total_out = ZERO
    subtitle_lines: list[str] = []
    extra_notes: list[str] = []

    if budget_id is not None:
        budget = db.get(Budget, budget_id)
        if not budget:
            raise ValueError("Budget non trovato")
        bsum = budget_engine.compute_budget_summary(db, budget)
        items = budget_engine.get_budget_statement_items(db, budget)

        opening_balance = quantize_eur(budget.allocated_amount_eur)
        running = opening_balance
        for item in items:
            idt = item["dt"]
            amt = item["signed_amount"]
            if df and idt < df:
                opening_balance = quantize_eur(opening_balance + amt)
                running = opening_balance
                continue
            if dt_to and idt > dt_to:
                continue
            running = quantize_eur(running + amt)
            if amt >= ZERO:
                total_in = quantize_eur(total_in + amt)
            else:
                total_out = quantize_eur(total_out + abs(amt))
            rows.append(
                {
                    "data": format_it_dt(idt),
                    "tipo": item["tipo"],
                    "descrizione": item["descrizione"],
                    "dare": f"{abs(amt):.2f}" if amt < ZERO else "",
                    "avere": f"{amt:.2f}" if amt > ZERO else "",
                    "saldo": f"{running:.2f}",
                }
            )

        title = f"Estratto Conto Budget — {budget.name}"
        grp = budget.group_name or "Nessun gruppo"
        members_str = ", ".join(bsum["member_names"]) if bsum["member_names"] else "Tutti"
        subtitle_lines = [
            f"<b>Gruppo:</b> {grp} &nbsp;|&nbsp; <b>Categoria:</b> {budget.category.value} &nbsp;|&nbsp; <b>Veicolo:</b> {bsum['vehicle_name']}",
            f"<b>Membri associati:</b> {members_str}",
        ]
        if bsum["member_breakdown"]:
            bd_text = ", ".join(f"{m['full_name']}: {m['amount_eur']} €" for m in bsum["member_breakdown"])
            extra_notes.append(f"<b>Ripartizione spese per membro nel budget:</b> {bd_text}")
        closing_balance = running
    elif user_id is not None:
        user = db.get(User, user_id)
        if not user:
            raise ValueError("Utente non trovato")
        usum = accounting_engine.get_user_balance_summary(db, user_id)
        entries = list(
            db.scalars(
                select(AccountingEntry)
                .where(AccountingEntry.user_id == user_id)
                .order_by(AccountingEntry.entry_date.asc(), AccountingEntry.id.asc())
            )
        )
        running = ZERO
        for e in entries:
            edt = to_rome(e.entry_date) or to_rome(e.created_at)
            assert edt is not None
            amt = quantize_eur(e.amount_eur)
            if df and edt < df:
                opening_balance = quantize_eur(opening_balance + amt)
                running = opening_balance
                continue
            if dt_to and edt > dt_to:
                continue
            running = quantize_eur(running + amt)
            if amt >= ZERO:
                total_in = quantize_eur(total_in + amt)
            else:
                total_out = quantize_eur(total_out + abs(amt))
            rows.append(
                {
                    "data": format_it_dt(edt),
                    "tipo": _LEDGER_TYPE_LABELS.get(e.entry_type.value, e.entry_type.value),
                    "descrizione": e.description + (" [Stornato]" if e.is_reversed else ""),
                    "dare": f"{abs(amt):.2f}" if amt < ZERO else "",
                    "avere": f"{amt:.2f}" if amt > ZERO else "",
                    "saldo": f"{running:.2f}",
                }
            )
        title = f"Estratto Conto Volontario — {user.full_name}"
        work_label = (
            "Consumi lavoro/ente (inclusi nel saldo)"
            if usum.get("work_costs_charged_to_users")
            else "Consumi lavoro (ente)"
        )
        subtitle_lines = [
            f"<b>Intestatario:</b> {user.full_name} ({user.email or 'Solo conti'}) &nbsp;|&nbsp; <b>Stato:</b> {'Attivo' if user.is_active else 'Disattivato'}",
            f"<b>Anticipi carburante:</b> {usum['fuel_advances']:.2f} € &nbsp;|&nbsp; <b>Consumi Svago:</b> {usum['personal_consumed']:.2f} € &nbsp;|&nbsp; <b>{work_label}:</b> {usum['work_consumed']:.2f} €",
        ]
        if usum.get("work_costs_charged_to_users"):
            extra_notes.append(
                f"<b>Nota quota Lavoro/Ente:</b> L'ente non sta attualmente rimborsando il carburante lavorativo. "
                f"Il saldo finale include <b>{usum['work_charged_to_user']:.2f} €</b> di quota lavoro temporaneamente a carico del volontario "
                "(soldi anticipati in attesa di eventuale rimborso dell'ente)."
            )
        closing_balance = running
    else:
        users_map = {u.id: u.full_name for u in db.scalars(select(User))}
        group_sum = accounting_engine.get_group_balance_summary(db)
        entries = list(
            db.scalars(
                select(AccountingEntry)
                .where(AccountingEntry.user_id.is_not(None))
                .order_by(AccountingEntry.entry_date.asc(), AccountingEntry.id.asc())
            )
        )
        running = ZERO
        for e in entries:
            edt = to_rome(e.entry_date) or to_rome(e.created_at)
            assert edt is not None
            amt = quantize_eur(e.amount_eur)
            if df and edt < df:
                opening_balance = quantize_eur(opening_balance + amt)
                running = opening_balance
                continue
            if dt_to and edt > dt_to:
                continue
            running = quantize_eur(running + amt)
            if amt >= ZERO:
                total_in = quantize_eur(total_in + amt)
            else:
                total_out = quantize_eur(total_out + abs(amt))
            uname = users_map.get(e.user_id, "Sistema") if e.user_id else "Ente"
            rows.append(
                {
                    "data": format_it_dt(edt),
                    "tipo": _LEDGER_TYPE_LABELS.get(e.entry_type.value, e.entry_type.value),
                    "descrizione": f"[{uname}] {e.description}" + (" [Stornato]" if e.is_reversed else ""),
                    "dare": f"{abs(amt):.2f}" if amt < ZERO else "",
                    "avere": f"{amt:.2f}" if amt > ZERO else "",
                    "saldo": f"{running:.2f}",
                }
            )
        title = "Estratto Conto Generale Flotta"
        if group_sum.get("work_costs_charged_to_users"):
            subtitle_lines = [
                "<b>Ambito:</b> Tutti i volontari (anticipi, consumi svago, consumi lavoro/ente temporaneamente a carico, rimborsi e pareggiamenti)"
            ]
            if group_sum["pending_work_reimbursement_eur"] > ZERO:
                extra_notes.append(
                    f"<b>Credito pendente verso l'ente:</b> {group_sum['pending_work_reimbursement_eur']:.2f} € "
                    f"(totale lavoro/ente: {group_sum['total_work_consumed']:.2f} €, rimborsi ricevuti: {group_sum['total_reimbursements']:.2f} €). "
                    "I saldi includono temporaneamente la quota lavoro/ente finché non arriverà un rimborso."
                )
        else:
            subtitle_lines = ["<b>Ambito:</b> Tutti i volontari (movimenti personali, anticipi, rimborsi e pareggiamenti)"]
        closing_balance = running

    period_label = (
        f"Dal {format_it_date(df) if df else 'inizio storico'} al {format_it_date(dt_to) if dt_to else format_it_date(now_rome())}"
    )
    subtitle_lines.append(f"<b>Periodo:</b> {period_label}")

    return {
        "title": title,
        "subtitle_lines": subtitle_lines,
        "extra_notes": extra_notes,
        "opening_balance": f"{opening_balance:.2f}",
        "total_in": f"{total_in:.2f}",
        "total_out": f"{total_out:.2f}",
        "closing_balance": f"{closing_balance:.2f}",
        "rows": rows,
    }


def _to_statement_pdf_bytes(db: Session, statement: dict[str, Any]) -> bytes:
    org_name, project_name = _get_header_config(db)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )
    styles = getSampleStyleSheet()
    elements: list[Any] = []

    elements.append(Paragraph(f"<b>{org_name}</b> — {project_name}", styles["Normal"]))
    elements.append(Paragraph(f"<b>{statement['title']}</b>", styles["Title"]))
    elements.append(Paragraph(f"Emesso il {format_it_dt(now_rome())} (Europe/Rome)", styles["Normal"]))
    elements.append(Spacer(1, 3 * mm))

    for line in statement["subtitle_lines"]:
        elements.append(Paragraph(line, styles["Normal"]))
    elements.append(Spacer(1, 4 * mm))

    kpi_data = [
        [
            Paragraph("<b>Saldo Iniziale</b>", styles["BodyText"]),
            Paragraph("<b>Totale Entrate / Avere (+)</b>", styles["BodyText"]),
            Paragraph("<b>Totale Uscite / Dare (-)</b>", styles["BodyText"]),
            Paragraph("<b>Saldo Finale</b>", styles["BodyText"]),
        ],
        [
            Paragraph(f"{statement['opening_balance']} €", styles["BodyText"]),
            Paragraph(f"+{statement['total_in']} €", styles["BodyText"]),
            Paragraph(f"-{statement['total_out']} €", styles["BodyText"]),
            Paragraph(f"<b>{statement['closing_balance']} €</b>", styles["BodyText"]),
        ],
    ]
    kpi_table = Table(kpi_data, colWidths=[45 * mm, 45 * mm, 45 * mm, 47 * mm])
    kpi_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eff6ff")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#93c5fd")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.append(kpi_table)
    elements.append(Spacer(1, 5 * mm))

    headers = [
        ("Data", "data", 28 * mm),
        ("Tipo", "tipo", 28 * mm),
        ("Descrizione", "descrizione", 68 * mm),
        ("Dare €", "dare", 19 * mm),
        ("Avere €", "avere", 19 * mm),
        ("Saldo €", "saldo", 20 * mm),
    ]
    table_data = [[Paragraph(f"<b>{label}</b>", styles["BodyText"]) for label, _, _ in headers]]
    for row in statement["rows"]:
        table_data.append([Paragraph(str(row.get(k, "")), styles["BodyText"]) for _, k, _ in headers])
    if not statement["rows"]:
        table_data.append(
            [Paragraph("Nessun movimento nel periodo selezionato.", styles["BodyText"]), "", "", "", "", ""]
        )

    table = Table(table_data, colWidths=[w for _, _, w in headers], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(table)

    for note in statement.get("extra_notes", []):
        elements.append(Spacer(1, 4 * mm))
        elements.append(Paragraph(note, styles["Normal"]))

    elements.append(Spacer(1, 6 * mm))
    elements.append(
        Paragraph(
            f"<i>Documento generato automaticamente dal ledger immutabile di {get_settings().app_name}.</i>",
            styles["Italic"],
        )
    )
    doc.build(elements)
    return buf.getvalue()


def _to_csv_bytes(headers: list[tuple[str, str]], rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM per compatibilità Excel italiano
    writer = csv.writer(buf, delimiter=";")
    writer.writerow([label for label, _ in headers])
    for row in rows:
        writer.writerow([row.get(key, "") for _, key in headers])
    return buf.getvalue().encode("utf-8")


def _to_pdf_bytes(
    db: Session,
    *,
    title: str,
    headers: list[tuple[str, str]],
    rows: list[dict[str, Any]],
    summary_lines: list[str] | None = None,
    extra_sections: list[dict[str, Any]] | None = None,
) -> bytes:
    org_name, project_name = _get_header_config(db)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )
    styles = getSampleStyleSheet()
    elements: list[Any] = []

    elements.append(Paragraph(f"<b>{org_name}</b> — {project_name}", styles["Normal"]))
    elements.append(Paragraph(f"<b>{title}</b>", styles["Title"]))
    elements.append(
        Paragraph(
            f"Generato il {format_it_dt(now_rome())} (Europe/Rome) — Riepilogo operativo estratto dal registro digitale.",
            styles["Normal"],
        )
    )
    elements.append(Spacer(1, 6 * mm))

    avail_width = landscape(A4)[0] - 24 * mm

    def _build_section_table(sec_headers: list[tuple[str, str]], sec_rows: list[dict[str, Any]]) -> Table:
        t_data = [[Paragraph(f"<b>{label}</b>", styles["BodyText"]) for label, _ in sec_headers]]
        for r in sec_rows:
            t_data.append(
                [Paragraph(str(r.get(key, "")), styles["BodyText"]) for _, key in sec_headers]
            )
        if not sec_rows:
            t_data.append(
                [Paragraph("Nessun dato presente per i filtri selezionati.", styles["BodyText"])]
                + [""] * (len(sec_headers) - 1)
            )
        c_width = avail_width / max(1, len(sec_headers))
        tbl = Table(t_data, colWidths=[c_width] * len(sec_headers), repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        return tbl

    elements.append(_build_section_table(headers, rows))

    if summary_lines:
        elements.append(Spacer(1, 6 * mm))
        for line in summary_lines:
            elements.append(Paragraph(line, styles["Normal"]))

    if extra_sections:
        for sec in extra_sections:
            elements.append(Spacer(1, 6 * mm))
            elements.append(Paragraph(f"<b>{sec['title']}</b>", styles["Heading3"]))
            if sec.get("subtitle"):
                elements.append(Paragraph(sec["subtitle"], styles["Normal"]))
                elements.append(Spacer(1, 2 * mm))
            elements.append(_build_section_table(sec["headers"], sec["rows"]))

    elements.append(Spacer(1, 6 * mm))
    elements.append(
        Paragraph(
            f"<i>Nota: Documento interno generato da {get_settings().app_name}. "
            "Verificare la conformità rispetto a eventuali moduli ufficiali dell'ente prima dell'invio formale.</i>",
            styles["Italic"],
        )
    )

    doc.build(elements)
    return buf.getvalue()


def _build_accounting_extra_sections(group_sum: dict[str, Any]) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    sugs = group_sum.get("suggested_settlements") or []
    if sugs:
        sug_rows = []
        for s in sugs:
            w_amt = quantize_eur(D(s.get("work_amount_eur") or "0"))
            p_amt = quantize_eur(D(s.get("personal_amount_eur") or s["amount_eur"]))
            note = (
                f"Include {w_amt:.2f} € lavoro/ente (in attesa rimborso)"
                if w_amt > ZERO
                else "Solo svago"
            )
            sug_rows.append(
                {
                    "da": s["from_user_name"],
                    "a": s["to_user_name"],
                    "totale": f"{quantize_eur(D(s['amount_eur'])):.2f}",
                    "svago": f"{p_amt:.2f}",
                    "lavoro": f"{w_amt:.2f}",
                    "nota": note,
                }
            )
        sections.append(
            {
                "title": "Pareggiamenti Consigliati (Split Svago / Lavoro Ente)",
                "subtitle": (
                    "Nei trasferimenti consigliati è indicata separatamente la quota Svago e la quota "
                    "carburante Lavoro/Ente che non sarebbe stata a carico dei volontari."
                    if group_sum.get("work_costs_charged_to_users")
                    else "Split informativo dei trasferimenti consigliati."
                ),
                "headers": [
                    ("Da", "da"),
                    ("A", "a"),
                    ("Totale €", "totale"),
                    ("Quota Svago €", "svago"),
                    ("Quota Lavoro/Ente €", "lavoro"),
                    ("Nota", "nota"),
                ],
                "rows": sug_rows,
            }
        )

    ent = group_sum.get("entity_summary") or {}
    by_refuel = ent.get("by_refuel") or []
    if by_refuel:
        ref_rows = []
        for item in by_refuel:
            ref_rows.append(
                {
                    "data": format_it_dt(item["refuel_date"]),
                    "veicolo": f"{item['vehicle_name']} ({item['vehicle_plate']})",
                    "pagatore": item["payer_name"],
                    "pieno": f"{quantize_eur(D(item['refuel_amount_eur'])):.2f}",
                    "km_lavoro": f"{item['work_km']} / {item['cycle_total_km'] or '-'} km ({item['work_pct']}%)",
                    "credito": f"{quantize_eur(D(item['entity_owed_eur'])):.2f}",
                }
            )
        by_payer = ent.get("by_payer") or []
        payer_subtitle = ""
        if by_payer:
            payer_subtitle = "<b>Totale per pagatore alla pompa:</b> " + ", ".join(
                f"{p['full_name']}: {quantize_eur(D(p['entity_owed_eur'])):.2f} €" for p in by_payer
            )
        sections.append(
            {
                "title": "Contatore Credito verso Ente per Pieno (al Pagatore)",
                "subtitle": payer_subtitle,
                "headers": [
                    ("Data Pieno", "data"),
                    ("Veicolo", "veicolo"),
                    ("Pagatore", "pagatore"),
                    ("Pieno €", "pieno"),
                    ("Km Lavoro / Ciclo", "km_lavoro"),
                    ("Credito Ente €", "credito"),
                ],
                "rows": ref_rows,
            }
        )

    burden = ent.get("by_volunteer_burden") or []
    if burden:
        burden_rows = [
            {
                "volontario": b["full_name"],
                "work_km": f"{b['work_km']} km",
                "quota_lavoro": f"{quantize_eur(D(b['work_charged_eur'] if group_sum.get('work_costs_charged_to_users') else b['work_consumed_eur'])):.2f}",
            }
            for b in burden
        ]
        sections.append(
            {
                "title": "Quota Lavoro/Ente Sostenuta dai Volontari",
                "subtitle": "Importi utili per calcolare eventuali rimborsi futuri ai singoli volontari.",
                "headers": [
                    ("Volontario", "volontario"),
                    ("Km Lavoro", "work_km"),
                    ("Quota Lavoro €", "quota_lavoro"),
                ],
                "rows": burden_rows,
            }
        )

    return sections


def export_report(
    db: Session,
    *,
    kind: str,
    fmt: str,
    filters: dict[str, Any] | None = None,
) -> tuple[bytes, str, str]:
    flt = filters or {}
    extra_sections: list[dict[str, Any]] | None = None
    if kind == "trips":
        rows = query_trips_report_rows(
            db,
            date_from=flt.get("date_from"),
            date_to=flt.get("date_to"),
            vehicle_id=flt.get("vehicle_id"),
            include_chain=flt.get("include_chain", True),
            user_id=flt.get("user_id"),
            driver_id=flt.get("driver_id"),
            trip_type=flt.get("trip_type"),
            destination=flt.get("destination"),
            budget_id=flt.get("budget_id"),
        )
        headers = [
            ("Data", "data"),
            ("Veicolo", "veicolo"),
            ("Targa", "targa"),
            ("Guidatore", "guidatore"),
            ("Passeggeri", "passeggeri"),
            ("Partenza", "partenza"),
            ("Destinazione", "destinazione"),
            ("Km Iniz.", "km_iniziali"),
            ("Km Fin.", "km_finali"),
            ("Km", "km_percorsi"),
            ("Tipo", "tipologia"),
            ("Convoglio", "convoglio"),
            ("Costo", "costo"),
        ]
        title = "Report Viaggi e Segmenti"
        total_km = sum(int(r["km_percorsi"] or 0) for r in rows)
        summary = [f"<b>Totale segmenti:</b> {len(rows)} — <b>Chilometri totali:</b> {total_km} km"]
    elif kind == "fuel":
        rows = query_fuel_report_rows(
            db,
            date_from=flt.get("date_from"),
            date_to=flt.get("date_to"),
            vehicle_id=flt.get("vehicle_id"),
            include_chain=flt.get("include_chain", True),
            budget_id=flt.get("budget_id"),
        )
        headers = [
            ("Data", "data"),
            ("Veicolo", "veicolo"),
            ("Targa", "targa"),
            ("Pagatore", "pagatore"),
            ("Km", "chilometraggio"),
            ("Δ Km", "km_dal_precedente"),
            ("Litri", "litri"),
            ("Importo €", "importo"),
            ("Valuta", "valuta_originale"),
            ("Orig.", "importo_originale"),
            ("€/L", "prezzo_litro"),
            ("Tipologia", "tipologia"),
            ("Foto", "rif_foto"),
            ("Quota Ente €", "quota_ente"),
        ]
        title = "Report Rifornimenti Carburante"
        total_eur = sum((D(r["importo"]) for r in rows), ZERO)
        total_lit = quantize_liters(sum((D(r["litri"]) for r in rows), ZERO))
        total_entity = quantize_eur(
            sum((D(r["quota_ente"]) for r in rows if r["quota_ente"] != "-"), ZERO)
        )
        summary = [
            f"<b>Totale rifornimenti:</b> {len(rows)} — <b>Litri totali:</b> {total_lit:.2f} L — "
            f"<b>Spesa complessiva:</b> {quantize_eur(total_eur):.2f} € — "
            f"<b>Quota Lavoro/Ente consolidata:</b> {total_entity:.2f} €"
        ]
    elif kind == "accounting":
        rows = query_accounting_report_rows(db, budget_id=flt.get("budget_id"))
        headers = [
            ("Volontario", "utente"),
            ("Email", "email"),
            ("Anticipi €", "anticipi"),
            ("Svago €", "consumi_personali"),
            ("Lavoro/Ente €", "consumi_lavoro"),
            ("Rimborsi €", "rimborsi"),
            ("Pag. Inviati €", "pagamenti_inviati"),
            ("Pag. Ricevuti €", "pagamenti_ricevuti"),
            ("Saldo Netto €", "saldo_netto"),
        ]
        title = "Report Contabile e Saldi Volontari"
        group_sum = accounting_engine.get_group_balance_summary(db, budget_id=flt.get("budget_id"))
        summary = [
            f"<b>Totale anticipi:</b> {group_sum['total_fuel_advances']:.2f} € — "
            f"<b>Consumi Svago:</b> {group_sum['total_personal_consumed']:.2f} € — "
            f"<b>Consumi Lavoro/Ente:</b> {group_sum['total_work_consumed']:.2f} € — "
            f"<b>Da rimborsare dall'ente:</b> {group_sum['pending_work_reimbursement_eur']:.2f} €"
        ]
        if group_sum.get("work_costs_charged_to_users"):
            summary.append(
                "<b>Nota:</b> Il Saldo Netto include temporaneamente i consumi Lavoro/Ente (ripartiti tra gli occupanti dei viaggi lavoro) "
                "perché l'ente non sta attualmente rimborsando il carburante lavorativo."
            )
        extra_sections = _build_accounting_extra_sections(group_sum)
    elif kind == "admin":
        rows = query_accounting_report_rows(db, budget_id=flt.get("budget_id"))
        headers = [
            ("Volontario", "utente"),
            ("Anticipi €", "anticipi"),
            ("Svago €", "consumi_personali"),
            ("Lavoro/Ente €", "consumi_lavoro"),
            ("Rimborsi €", "rimborsi"),
            ("Saldo Netto €", "saldo_netto"),
        ]
        title = "Report Amministrativo Riepilogativo"
        trips_rows = query_trips_report_rows(
            db, date_from=flt.get("date_from"), date_to=flt.get("date_to"), budget_id=flt.get("budget_id")
        )
        fuel_rows = query_fuel_report_rows(
            db, date_from=flt.get("date_from"), date_to=flt.get("date_to"), budget_id=flt.get("budget_id")
        )
        group_sum = accounting_engine.get_group_balance_summary(db, budget_id=flt.get("budget_id"))
        summary = [
            f"<b>Segmenti registrati:</b> {len(trips_rows)} — <b>Rifornimenti:</b> {len(fuel_rows)}",
            f"<b>Totale anticipi:</b> {group_sum['total_fuel_advances']:.2f} € — "
            f"<b>Totale consumi Lavoro/Ente:</b> {group_sum['total_work_consumed']:.2f} € — "
            f"<b>Totale consumi Svago:</b> {group_sum['total_personal_consumed']:.2f} € — "
            f"<b>Da rimborsare dall'ente:</b> {group_sum['pending_work_reimbursement_eur']:.2f} €",
        ]
        if group_sum.get("work_costs_charged_to_users"):
            summary.append(
                "<b>Nota:</b> Il Saldo Netto include temporaneamente i consumi Lavoro/Ente in attesa di eventuale rimborso dell'ente."
            )
        extra_sections = _build_accounting_extra_sections(group_sum)
    elif kind == "statement":
        st = query_statement_report(
            db,
            user_id=flt.get("user_id"),
            budget_id=flt.get("budget_id"),
            date_from=flt.get("date_from"),
            date_to=flt.get("date_to"),
        )
        ts = now_rome().strftime("%Y%m%d_%H%M")
        if fmt == "pdf":
            return _to_statement_pdf_bytes(db, st), "application/pdf", f"scu_estratto_conto_{ts}.pdf"
        if fmt == "csv":
            st_headers = [
                ("Data", "data"),
                ("Tipo", "tipo"),
                ("Descrizione", "descrizione"),
                ("Dare €", "dare"),
                ("Avere €", "avere"),
                ("Saldo Progressivo €", "saldo"),
            ]
            return _to_csv_bytes(st_headers, st["rows"]), "text/csv; charset=utf-8", f"scu_estratto_conto_{ts}.csv"
        raise ValueError(f"Formato non supportato: {fmt}")
    else:
        raise ValueError(f"Tipo report non supportato: {kind}")

    ts = now_rome().strftime("%Y%m%d_%H%M")
    if fmt == "csv":
        return _to_csv_bytes(headers, rows), "text/csv; charset=utf-8", f"scu_report_{kind}_{ts}.csv"
    if fmt == "pdf":
        return (
            _to_pdf_bytes(
                db,
                title=title,
                headers=headers,
                rows=rows,
                summary_lines=summary,
                extra_sections=extra_sections,
            ),
            "application/pdf",
            f"scu_report_{kind}_{ts}.pdf",
        )
    raise ValueError(f"Formato non supportato: {fmt}")
