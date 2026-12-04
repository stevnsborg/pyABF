"""Wording the builders generate, in Danish ("da") and English ("en"), and small formatters.

The renderer (pyabf.documents) has its own labels for headings; these are the sentences and
item titles that come from the data, so they follow the language of the association's style.
"""

from datetime import date
from decimal import Decimal

MONTHS = {
    "da": ["januar", "februar", "marts", "april", "maj", "juni", "juli", "august",
           "september", "oktober", "november", "december"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"],
}

TEXT = {
    "da": {
        "charge_kind": {
            "common_charge": "Fællesudgifter", "reserve_fund": "Grundfond / reservefond",
            "extra_charge": "Ekstraordinær opkrævning", "heating_aconto": "A conto varme",
            "water_aconto": "A conto vand", "fee": "Gebyr", "other": "Opkrævning",
        },
        "already_paid": "Allerede betalt",
        "number_pending": "[[tildeles ved udstedelse]]",
        "earlier_arrears": ("Restance fra tidligere opkrævninger: {amount}. Beløbet er ikke med i "
                            "denne faktura og skal betales separat."),
        "owner_of": "ejer af lejl. {unit}",
        "and": "og",
        # reminder
        "reminder_title": "Rykker for betaling",
        "reminder_nth": "{n}. rykker for betaling",
        "reminder_intro": ("Vi kan ikke se, at følgende opkrævninger for lejl. {unit} er betalt. "
                           "Vi beder dig betale det skyldige beløb senest {deadline}."),
        "reminder_table": "| Forfald | Opkrævning | Beløb inkl. moms | Betalt | Mangler |",
        "reminder_total": "I alt",
        "reminder_fee": "Rykkergebyr",
        "reminder_pay": "Betal til reg.nr. {reg}, konto {account}, og skriv lejl. {unit} i teksten.",
        "reminder_close": ("Har du betalt inden for de seneste dage, kan du se bort fra denne rykker. "
                           "Kontakt os, hvis du har spørgsmål til opgørelsen."),
        "fact_unit": "Lejlighed", "fact_arrears": "Restance i alt", "fact_deadline": "Betales senest",
        # sales notice
        "price_label": "Købesum",
        "for_sale": "Lejlighed til salg",
        "improvement_hl": "{title} ({year})",
        "deficit_unit": "{title} ({component}). Ansvar: {resp}.{cost}",
        "deficit_common": "Fælles: {title} ({component}){due}.",
        "deficit_cost": " Anslået udbedring {amount}.",
        "valuation": "vurderingsrapport af {date}",
        "valuation_by": " ved {valuer}",
        "valuation_ref": " (sag {ref})",
        "item_ref": "pkt. {ref}",
        "deduction": "Fradrag",
        "deficit_due": ", planlagt udbedret senest {date}",
        "responsibility": {"owner": "ejer", "association": "foreningen", "shared": "delt",
                           "unknown": "ikke afklaret"},
        "board_contact": "Bestyrelsen, {email}",
        "unit_type": "Lejlighedstype {code}: {name}.",
        # agenda
        "item_approve": "Godkendelse af dagsorden og referat fra sidste møde",
        "item_finance": "Økonomi",
        "finance_budget": "Budget mod forbrug {fy}: {lines}.",
        "finance_budget_line": "{name} {pct} af budget",
        "finance_invoices": "Ubetalte leverandørfakturaer: {n}, i alt {amount}.",
        "finance_arrears": "Restancer: {n} lejligheder, i alt {amount}.",
        "item_sales": "Ejerskifter",
        "sale_line": "Lejl. {unit}: overtagelse {date}",
        "item_work_orders": "Ansøgninger og arbejdsordrer",
        "wo_line": "{ref} {where}: {title}",
        "wo_cost": " (anslået {amount})",
        "common_area": "fællesareal",
        "unit_short": "lejl. {unit}",
        "item_deficits": "Mangler med høj prioritet",
        "deficit_line": "{where}: {title} ({component})",
        "item_aob": "Eventuelt",
        "general_items": [
            ("Valg af dirigent og referent", "decision"),
            ("Bestyrelsens beretning", "orientation"),
            ("Forelæggelse og godkendelse af årsregnskab", "decision"),
            ("Forelæggelse og godkendelse af budget og fællesudgifter", "decision"),
            ("Indkomne forslag", "decision"),
            ("Valg af bestyrelsesmedlemmer og suppleanter", "decision"),
            ("Valg af revisor", "decision"),
            ("Eventuelt", None),
        ],
        "all_owners": "Alle ejere",
        "board_roles": {"chair": "formand", "vice_chair": "næstformand", "treasurer": "kasserer",
                        "secretary": "sekretær", "member": "bestyrelsesmedlem", "alternate": "suppleant"},
        "meeting_roles": {"chair": "dirigent", "minute_taker": "referent", "administrator": "administrator",
                          "auditor": "revisor", "guest": "gæst", "owner": "ejer", "member": ""},
        "proxy": "fuldmagt til {holder}",
        "for_unit": "lejl. {unit}",
        # letters
        "wo_title": {
            "approved": "Godkendelse: {title}",
            "approved_with_conditions": "Godkendelse med vilkår: {title}",
            "rejected": "Afgørelse: {title}",
            "info_requested": "Vi mangler oplysninger: {title}",
        },
        "wo_title_default": "Status på din sag: {title}",
        "wo_body": {
            "approved": "Bestyrelsen har godkendt arbejdet beskrevet i din ansøgning.",
            "approved_with_conditions": ("Bestyrelsen har godkendt arbejdet beskrevet i din ansøgning "
                                         "på følgende vilkår:\n\n[[vilkår]]"),
            "rejected": "Bestyrelsen kan desværre ikke godkende arbejdet. Begrundelse:\n\n[[begrundelse]]",
            "info_requested": "Før bestyrelsen kan behandle din ansøgning, mangler vi:\n\n[[hvad mangler]]",
        },
        "wo_body_default": "Din sag har status: {status}.",
        "wo_next": "Næste skridt: {text}",
        "fact_case": "Sag", "fact_decision": "Bestyrelsens beslutning", "fact_payer": "Udgiften afholdes af",
        "payer": {"owner": "ejer", "association": "foreningen", "insurance": "forsikring", "shared": "delt"},
        "status": {"received": "modtaget", "under_review": "under behandling", "quote_requested":
                   "tilbud indhentes", "ordered": "bestilt", "in_progress": "i gang", "completed": "udført",
                   "inspected": "kontrolleret", "closed": "afsluttet", "cancelled": "annulleret"},
        "deficit_title": "Mangel: {title}",
        "deficit_body_owner": ("Ved {source} er der registreret en mangel i lejl. {unit}, som efter "
                               "bestyrelsens vurdering hører under ejers vedligeholdelsespligt."),
        "deficit_body_assoc": ("Ved {source} er der registreret en mangel i lejl. {unit}. Foreningen "
                               "sørger for udbedringen og kontakter dig om adgang."),
        "deficit_body_common": "Der er registreret en mangel ved {component}. Foreningen sørger for udbedringen.",
        "source": {"inspection": "gennemgang", "owner_report": "din henvendelse", "board": "bestyrelsens gennemgang",
                   "condition_report": "tilstandsrapporten", "energy_label": "energimærkningen",
                   "authority": "myndighedernes henvendelse", "other": "gennemgang"},
        "fact_what": "Hvad", "fact_where": "Hvor", "fact_when": "Udbedres senest",
        "fact_severity": "Alvor", "fact_resp": "Ansvar", "fact_cost": "Anslået udgift",
        "severity": {"low": "lav", "medium": "middel", "high": "høj", "critical": "kritisk"},
    },
    "en": {
        "charge_kind": {
            "common_charge": "Common charges", "reserve_fund": "Reserve fund",
            "extra_charge": "Extraordinary charge", "heating_aconto": "Heating on account",
            "water_aconto": "Water on account", "fee": "Fee", "other": "Charge",
        },
        "already_paid": "Already paid",
        "number_pending": "[[assigned when issued]]",
        "earlier_arrears": ("Arrears from earlier charges: {amount}. This amount is not on this invoice "
                            "and must be paid separately."),
        "owner_of": "owner of unit {unit}",
        "and": "and",
        "reminder_title": "Payment reminder",
        "reminder_nth": "Payment reminder no. {n}",
        "reminder_intro": ("We cannot see that the following charges for unit {unit} have been paid. "
                           "Please pay the amount due by {deadline}."),
        "reminder_table": "| Due | Charge | Amount incl. VAT | Paid | Outstanding |",
        "reminder_total": "Total",
        "reminder_fee": "Reminder fee",
        "reminder_pay": "Pay to reg. no. {reg}, account {account}, quoting unit {unit}.",
        "reminder_close": ("If you have paid within the last few days, please disregard this reminder. "
                           "Contact us if you have questions about the statement."),
        "fact_unit": "Unit", "fact_arrears": "Total outstanding", "fact_deadline": "Pay by",
        "price_label": "Purchase price",
        "for_sale": "Flat for sale",
        "improvement_hl": "{title} ({year})",
        "deficit_unit": "{title} ({component}). Responsibility: {resp}.{cost}",
        "deficit_common": "Common areas: {title} ({component}){due}.",
        "deficit_cost": " Estimated repair {amount}.",
        "valuation": "the valuation report of {date}",
        "valuation_by": " by {valuer}",
        "valuation_ref": " (case {ref})",
        "item_ref": "item {ref}",
        "deduction": "Deduction",
        "deficit_due": ", to be fixed by {date}",
        "responsibility": {"owner": "owner", "association": "association", "shared": "shared",
                           "unknown": "not settled"},
        "board_contact": "The board, {email}",
        "unit_type": "Unit type {code}: {name}.",
        "item_approve": "Approval of the agenda and the minutes of the last meeting",
        "item_finance": "Finances",
        "finance_budget": "Budget vs actual {fy}: {lines}.",
        "finance_budget_line": "{name} {pct} of budget",
        "finance_invoices": "Unpaid supplier invoices: {n}, total {amount}.",
        "finance_arrears": "Arrears: {n} units, total {amount}.",
        "item_sales": "Changes of ownership",
        "sale_line": "Unit {unit}: takeover {date}",
        "item_work_orders": "Applications and work orders",
        "wo_line": "{ref} {where}: {title}",
        "wo_cost": " (estimated {amount})",
        "common_area": "common area",
        "unit_short": "unit {unit}",
        "item_deficits": "High-priority defects",
        "deficit_line": "{where}: {title} ({component})",
        "item_aob": "Any other business",
        "general_items": [
            ("Election of chair of meeting and minute-taker", "decision"),
            ("The board's report", "orientation"),
            ("Presentation and approval of the annual accounts", "decision"),
            ("Presentation and approval of the budget and common charges", "decision"),
            ("Proposals received", "decision"),
            ("Election of board members and alternates", "decision"),
            ("Election of auditor", "decision"),
            ("Any other business", None),
        ],
        "all_owners": "All owners",
        "board_roles": {"chair": "chair", "vice_chair": "vice-chair", "treasurer": "treasurer",
                        "secretary": "secretary", "member": "board member", "alternate": "alternate"},
        "meeting_roles": {"chair": "chair of meeting", "minute_taker": "minute-taker",
                          "administrator": "administrator", "auditor": "auditor", "guest": "guest",
                          "owner": "owner", "member": ""},
        "proxy": "proxy held by {holder}",
        "for_unit": "unit {unit}",
        "wo_title": {
            "approved": "Approval: {title}",
            "approved_with_conditions": "Approval with conditions: {title}",
            "rejected": "Decision: {title}",
            "info_requested": "Information needed: {title}",
        },
        "wo_title_default": "Status of your case: {title}",
        "wo_body": {
            "approved": "The board has approved the work described in your application.",
            "approved_with_conditions": ("The board has approved the work described in your application, "
                                         "on the following conditions:\n\n[[conditions]]"),
            "rejected": "Unfortunately the board cannot approve the work. Reason:\n\n[[reason]]",
            "info_requested": "Before the board can consider your application, we need:\n\n[[what is missing]]",
        },
        "wo_body_default": "Your case has status: {status}.",
        "wo_next": "Next step: {text}",
        "fact_case": "Case", "fact_decision": "Board decision", "fact_payer": "Cost paid by",
        "payer": {"owner": "owner", "association": "association", "insurance": "insurance", "shared": "shared"},
        "status": {"received": "received", "under_review": "under review", "quote_requested":
                   "quote requested", "ordered": "ordered", "in_progress": "in progress", "completed":
                   "completed", "inspected": "inspected", "closed": "closed", "cancelled": "cancelled"},
        "deficit_title": "Defect: {title}",
        "deficit_body_owner": ("A defect has been registered in unit {unit} following {source}. In the "
                               "board's view it falls under the owner's maintenance obligation."),
        "deficit_body_assoc": ("A defect has been registered in unit {unit} following {source}. The "
                               "association will arrange the repair and contact you about access."),
        "deficit_body_common": "A defect has been registered at {component}. The association will arrange the repair.",
        "source": {"inspection": "an inspection", "owner_report": "your report", "board": "the board's inspection",
                   "condition_report": "the condition report", "energy_label": "the energy label",
                   "authority": "a notice from the authorities", "other": "an inspection"},
        "fact_what": "What", "fact_where": "Where", "fact_when": "To be fixed by",
        "fact_severity": "Severity", "fact_resp": "Responsibility", "fact_cost": "Estimated cost",
        "severity": {"low": "low", "medium": "medium", "high": "high", "critical": "critical"},
    },
}


def texts(language: str) -> dict:
    return TEXT.get(language, TEXT["da"])


def fmt_money(value: Decimal | float | None, language: str = "da", decimals: int = 2) -> str:
    if value is None:
        return ""
    s = f"{float(value):,.{decimals}f}"
    if language == "da":
        return s.replace(",", "\0").replace(".", ",").replace("\0", ".") + " kr."
    return f"DKK {s}"


def fmt_date(d: date | None, language: str = "da") -> str:
    if d is None:
        return ""
    month = MONTHS.get(language, MONTHS["da"])[d.month - 1]
    return f"{d.day}. {month} {d.year}" if language == "da" else f"{d.day} {month} {d.year}"


def fmt_period(start: date, end: date, language: str = "da") -> str:
    """'januar–marts 2026' for whole months, else 'd. month yyyy–d. month yyyy'."""
    months = MONTHS.get(language, MONTHS["da"])
    next_day = date.fromordinal(end.toordinal() + 1)
    whole = start.day == 1 and next_day.day == 1
    if whole and start.year == end.year:
        if start.month == end.month:
            return f"{months[start.month - 1]} {start.year}"
        return f"{months[start.month - 1]}–{months[end.month - 1]} {start.year}"
    return f"{fmt_date(start, language)}–{fmt_date(end, language)}"


def fmt_pct(value: float, language: str = "da") -> str:
    s = f"{value * 100:.0f} %"
    return s
