from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable

CENT = Decimal("0.01")
UNIT_COST_QUANT = Decimal("0.000001")
PRICE_LITER_QUANT = Decimal("0.0001")
LITER_QUANT = Decimal("0.001")
ZERO = Decimal("0.00")


def D(value: Decimal | int | float | str | None) -> Decimal:
    """Converte in Decimal in modo sicuro senza introdurre imprecisioni float."""
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Valore decimale non valido: {value!r}") from exc


def quantize_eur(value: Decimal | int | float | str | None) -> Decimal:
    """Arrotonda ai centesimi con regola commerciale esplicita ROUND_HALF_UP."""
    return D(value).quantize(CENT, rounding=ROUND_HALF_UP)


def quantize_unit_cost(value: Decimal | int | float | str | None) -> Decimal:
    """Arrotonda il costo chilometrico a 6 decimali."""
    return D(value).quantize(UNIT_COST_QUANT, rounding=ROUND_HALF_UP)


def quantize_price_liter(value: Decimal | int | float | str | None) -> Decimal:
    return D(value).quantize(PRICE_LITER_QUANT, rounding=ROUND_HALF_UP)


def quantize_liters(value: Decimal | int | float | str | None) -> Decimal:
    return D(value).quantize(LITER_QUANT, rounding=ROUND_HALF_UP)


def split_amount_equally(
    total: Decimal | int | float | str,
    participant_ids: Iterable[int],
) -> dict[int, Decimal]:
    """
    Ripartisce un importo in EUR equamente tra i partecipanti.
    - Deduplica e ordina gli ID in ordine ascendente per garantire determinismo assoluto.
    - Distribuisce eventuali centesimi residui (1 centesimo per volta) ai primi
      partecipanti in ordine di ID così che sum(quote) == quantize_eur(total) sempre.
    """
    unique_ids = sorted(set(int(uid) for uid in participant_ids))
    if not unique_ids:
        raise ValueError("Almeno un partecipante richiesto per la ripartizione")

    total_q = quantize_eur(total)
    total_cents = int((total_q * 100).to_integral_value(rounding=ROUND_HALF_UP))
    n = len(unique_ids)

    sign = -1 if total_cents < 0 else 1
    abs_cents = abs(total_cents)
    base_cents, remainder = divmod(abs_cents, n)

    shares: dict[int, Decimal] = {}
    for idx, uid in enumerate(unique_ids):
        extra = 1 if idx < remainder else 0
        cents = sign * (base_cents + extra)
        shares[uid] = (Decimal(cents) / Decimal(100)).quantize(CENT)

    return shares
