from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable

from sqlalchemy.orm import Session

CENT = Decimal("0.01")
UNIT_COST_QUANT = Decimal("0.000001")
PRICE_LITER_QUANT = Decimal("0.0001")
LITER_QUANT = Decimal("0.001")
EXCHANGE_RATE_QUANT = Decimal("0.000001")
ZERO = Decimal("0.00")
SUPPORTED_CURRENCIES = ("EUR", "ZAR")
DEFAULT_ZAR_PER_EUR = Decimal("20.00")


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


def quantize_exchange_rate(value: Decimal | int | float | str | None) -> Decimal:
    """Arrotonda il tasso di cambio ZAR/EUR a 6 decimali."""
    return D(value).quantize(EXCHANGE_RATE_QUANT, rounding=ROUND_HALF_UP)


def normalize_currency(currency: str | None) -> str:
    """Normalizza e valida il codice valuta (EUR o ZAR)."""
    curr = (currency or "EUR").strip().upper()
    if curr not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Valuta non supportata: {curr!r}. Valute consentite: EUR, ZAR")
    return curr


def get_default_zar_per_eur(db: Session) -> Decimal:
    """Legge il tasso di cambio predefinito ZAR per 1 EUR dalle impostazioni applicative."""
    from app.models.system import AppSetting

    setting = db.get(AppSetting, "zar_per_eur")
    if setting is not None:
        try:
            rate = quantize_exchange_rate(setting.value)
            if rate > Decimal("0"):
                return rate
        except ValueError:
            pass
    return DEFAULT_ZAR_PER_EUR


def resolve_monetary_input(
    db: Session,
    *,
    amount_eur: Decimal | None = None,
    amount: Decimal | None = None,
    currency: str | None = "EUR",
    exchange_rate_zar_per_eur: Decimal | None = None,
    allow_zero: bool = False,
) -> tuple[Decimal, str, Decimal, Decimal | None]:
    """
    Risolve un input monetario espresso in EUR o ZAR nel valore canonico in EUR.
    Restituisce (resolved_eur, resolved_currency, original_amount, used_rate_or_none).
    """
    if amount is not None:
        curr = normalize_currency(currency)
        orig_amt = quantize_eur(amount)
        if allow_zero:
            if orig_amt < ZERO:
                raise ValueError("L'importo non può essere negativo")
        elif orig_amt <= ZERO:
            raise ValueError("L'importo deve essere positivo")

        if curr == "ZAR":
            rate = (
                quantize_exchange_rate(exchange_rate_zar_per_eur)
                if exchange_rate_zar_per_eur is not None
                else get_default_zar_per_eur(db)
            )
            if rate <= Decimal("0"):
                raise ValueError("Il tasso di cambio ZAR/EUR deve essere positivo")
            eur_amt = quantize_eur(orig_amt / rate)
            if not allow_zero and eur_amt <= ZERO:
                raise ValueError("Importo convertito in EUR troppo piccolo")
            return eur_amt, "ZAR", orig_amt, rate

        return orig_amt, "EUR", orig_amt, None

    if amount_eur is not None:
        curr = normalize_currency(currency)
        if curr == "ZAR":
            raise ValueError("Per importi in ZAR specificare il campo 'amount'")
        eur_amt = quantize_eur(amount_eur)
        if allow_zero:
            if eur_amt < ZERO:
                raise ValueError("L'importo non può essere negativo")
        elif eur_amt <= ZERO:
            raise ValueError("L'importo deve essere positivo")
        return eur_amt, "EUR", eur_amt, None

    raise ValueError("Importo obbligatorio")


def format_zar_audit_tag(
    original_currency: str | None,
    original_amount: Decimal | int | float | str | None,
    rate: Decimal | int | float | str | None,
) -> str:
    """Restituisce un suffisso leggibile per movimenti originati in Rand (ZAR)."""
    if (original_currency or "EUR").upper() != "ZAR" or rate is None:
        return ""
    rate_q = quantize_exchange_rate(rate)
    rate_str = f"{rate_q:.2f}" if rate_q == rate_q.quantize(CENT) else str(rate_q.normalize())
    return f" [R {quantize_eur(original_amount):.2f} @ {rate_str} R/€]"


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
