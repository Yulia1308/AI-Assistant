"""
Список режимов, которые нужно проверить вручную.

Режимы извлекаются из текста языковой моделью, поэтому часть записей может быть
неполной или неточной. Здесь они отбираются по простым правилам: каждая запись
получает список причин, по которым ей нельзя доверять без проверки по источнику.
"""

from typing import Dict, List

from ai_assistant.regime_regression import RegimeRegression

POROSITY_MAX = 100.0
DISTANCE_MAX_MM = 1000.0
TEMPERATURE_MAX_C = 20000.0


def _to_float(value):
    try:
        return float(str(value).replace(',', '.'))
    except (TypeError, ValueError):
        return None


def review_reasons(regime: Dict) -> List[str]:
    """Причины, по которым режим требует ручной проверки (пустой список - всё в порядке)."""
    reasons = []

    method = (regime.get('method') or '').strip()
    if not method:
        reasons.append('не указан метод напыления')

    if not (regime.get('coating_material') or '').strip():
        reasons.append('не указан материал покрытия')

    porosity = _to_float(regime.get('porosity_percent'))
    if porosity is not None and not (0 <= porosity <= POROSITY_MAX):
        reasons.append(f'пористость {porosity} % вне диапазона 0-100')

    distance = regime.get('distance_mm')
    if distance is not None and not (0 < float(distance) <= DISTANCE_MAX_MM):
        reasons.append(f'дистанция {distance} мм выглядит неправдоподобно')

    temperature = regime.get('temperature_c')
    if temperature is not None and not (0 < float(temperature) <= TEMPERATURE_MAX_C):
        reasons.append(f'температура {temperature} C выглядит неправдоподобно')

    # единицы измерения (units.py): нераспознанные единицы, обрезанные записи, значения вне диапазона
    raw_issues = regime.get('unit_issues')
    if raw_issues:
        try:
            import json
            for item in json.loads(raw_issues):
                reasons.append(f"{item.get('key')}: {item.get('reason')}")
        except (ValueError, TypeError, AttributeError):
            pass

    raw_ref = regime.get('ref_issues')
    if raw_ref:
        try:
            import json
            reasons.extend(json.loads(raw_ref))
        except (ValueError, TypeError):
            pass

    return reasons


def is_other_method(regime: Dict) -> bool:
    """Метод указан, но это не газотермическое напыление (проверять нечего, режим просто не используется)."""
    return bool((regime.get('method') or '').strip()) and not RegimeRegression.is_regression_regime(regime)


def build_review_list(regimes: List[Dict]) -> List[Dict]:
    """Режимы с причинами проверки, сначала самые проблемные."""
    items = []
    for r in regimes:
        if is_other_method(r):
            continue
        reasons = review_reasons(r)
        if reasons:
            items.append({
                'regime_id': r.get('regime_id'),
                'doc_id': r.get('doc_id'),
                'method': r.get('method') or '',
                'coating_material': r.get('coating_material') or '',
                'source_page': r.get('source_page'),
                'reasons': reasons,
            })
    items.sort(key=lambda x: -len(x['reasons']))
    return items
