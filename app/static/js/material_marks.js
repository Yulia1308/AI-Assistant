// Пометки «не проверено» у материалов в расчётах: в списке выбора материалов и в начальных условиях.
// Данные берутся из справочника (/assistant/catalog/status). Скрипт ничего не меняет в логике страниц.
(function () {
    let status = null;
    let scheduled = false;

    async function load() {
        try {
            const r = await fetch('/assistant/catalog/status');
            const d = await r.json();
            if (!r.ok || !d.items) return;
            status = {};
            d.items.forEach(m => { status[m.material_id] = m; });
            mark();
        } catch (e) { /* справочник недоступен: пометок нет */ }
    }

    const q = s => encodeURIComponent(s);
    function srcText(m) {
        return (m.sources || []).map(x => `${x.title}: ${x.label}` + (x.detail && x.detail !== x.label ? ` (${x.detail})` : '')).join('\n');
    }
    function askLink(m) {
        const text = `Найди ${m.missing.join(', ').toLowerCase()} для материала ${m.name} и укажи источник`;
        return `<a class="mark-ask" href="/assistant/?q=${q(text)}" target="_blank" style="margin-left:6px;font-size:0.75rem;">Найти с помощью ассистента</a>`;
    }
    function extras(m) {
        let html = '';
        if (m.sources && m.sources.length) {
            const labels = [...new Set(m.sources.map(x => x.label))].join(', ');
            html += `<span class="mark-src" style="margin-left:6px;color:#64748b;font-size:0.75rem;" title="${srcText(m).replace(/"/g, '&quot;')}">источник: ${labels}</span>`;
        }
        if (m.missing && m.missing.length) {
            html += `<span class="mark-miss" style="margin-left:6px;padding:1px 7px;border-radius:9px;background:#fee2e2;color:#991b1b;font-size:0.75rem;" title="Для расчёта нужны: плотность, теплопроводность, теплоёмкость">нет: ${m.missing.join(', ')}</span>` + askLink(m);
        }
        return html;
    }

    function tip(m) {
        return 'Не проверено: ' + m.unverified.join(', ') + (m.gigachat ? '. Часть значений от GigaChat.' : '');
    }

    function mark() {
        scheduled = false;
        if (!status) return;
        document.querySelectorAll('input[name="material_ids"]').forEach(cb => {
            const m = status[cb.value];
            const label = cb.closest('label');
            if (m && label && !label.dataset.extras) {
                label.dataset.extras = '1';
                label.insertAdjacentHTML('beforeend', extras(m));
            }
            if (!m || m.verified || !label || label.querySelector('.mark-unver')) return;
            label.insertAdjacentHTML('beforeend',
                `<span class="mark-unver" style="margin-left:6px;padding:1px 7px;border-radius:9px;background:#fef3c7;color:#92400e;font-size:0.75rem;" title="${tip(m).replace(/"/g, '&quot;')}">не проверено</span>`);
            label.style.background = '#fffbeb';
        });
        document.querySelectorAll('select[name*="material_id"]').forEach(sel => {
            if (sel.value && !sel.dataset.infoShown) { sel.dataset.infoShown = '1'; }
            selectInfo(sel);
        });
        document.querySelectorAll('select[name*="material_id"] option').forEach(o => {
            const m = status[o.value];
            if (!m || m.verified || o.dataset.marked) return;
            o.dataset.marked = '1';
            o.textContent = '⚠ ' + o.textContent + ' (не проверено)';
            o.title = tip(m) + (srcText(m) ? '\nИсточники:\n' + srcText(m) : '');
        });
    }

    // Под списком материала в начальных условиях: источник свойств и кнопка поиска, если свойства не хватает
    function selectInfo(sel) {
        let box = sel.nextElementSibling;
        if (!box || !box.classList.contains('mark-info')) {
            box = document.createElement('div');
            box.className = 'mark-info';
            box.style.cssText = 'flex-basis:100%;font-size:0.75rem;margin-top:2px;';
            sel.insertAdjacentElement('afterend', box);
            sel.addEventListener('change', () => selectInfo(sel));
        }
        const m = status && status[sel.value];
        const html = m ? extras(m) : '';
        if (box.dataset.html !== html) {          // без лишних перерисовок: страница следит за изменениями
            box.dataset.html = html;
            box.innerHTML = html;
        }
    }

    function schedule() {
        if (scheduled) return;
        scheduled = true;
        setTimeout(mark, 50);
    }

    document.addEventListener('DOMContentLoaded', () => {
        load();
        new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true });
    });
})();
