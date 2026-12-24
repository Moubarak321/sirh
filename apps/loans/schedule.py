"""Échéancier de remboursement : fonctions pures (aucun accès base), entièrement testables.

Deux méthodes (à valider par les RH et la comptabilité, le manuel fixant seulement « 2 % par an ») :
  - ``annuity`` : mensualités constantes, intérêts sur le capital restant dû, taux mensuel = taux annuel / 12 ;
  - ``simple``  : capital linéaire, intérêts simples (capital × taux × durée / 12) répartis à parts égales.
Aucun intérêt n'est calculé pendant le différé. Montants arrondis au franc ; la dernière échéance absorbe l'écart d'arrondi.
"""
import datetime
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0")


def _round(x):
    return Decimal(x).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def add_months(period, n):
    """Premier jour du mois situé ``n`` mois après celui de ``period``."""
    idx = period.year * 12 + (period.month - 1) + n
    return datetime.date(idx // 12, idx % 12 + 1, 1)


def build_schedule(principal, annual_rate_pct, installments, first_period, method="annuity"):
    """Retourne la liste de dicts ``number, period, principal, interest, amount`` (une ligne par échéance)."""
    principal = Decimal(principal)
    if installments < 1:
        raise ValueError("Au moins une échéance est requise.")
    rate = Decimal(annual_rate_pct) / Decimal("100")
    rows = []
    if method == "simple":
        total_interest = _round(principal * rate * Decimal(installments) / Decimal("12"))
        remaining_p, remaining_i = principal, total_interest
        for n in range(1, installments + 1):
            last = n == installments
            p = remaining_p if last else _round(principal / installments)
            i = remaining_i if last else _round(total_interest / installments)
            rows.append(dict(number=n, period=add_months(first_period, n - 1), principal=p, interest=i, amount=p + i))
            remaining_p -= p
            remaining_i -= i
        return rows
    monthly = rate / Decimal("12")
    if monthly == 0:
        payment = principal / installments
    else:
        payment = principal * monthly / (1 - (1 + monthly) ** (-installments))
    payment = _round(payment)
    remaining = principal
    for n in range(1, installments + 1):
        interest = _round(remaining * monthly)
        if n == installments:
            p = remaining
        else:
            p = min(payment - interest, remaining)
        rows.append(dict(number=n, period=add_months(first_period, n - 1), principal=p, interest=interest, amount=p + interest))
        remaining -= p
    return rows


def total_cost(rows):
    return sum((r["amount"] for r in rows), ZERO)
