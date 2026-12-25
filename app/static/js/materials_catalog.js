// Справочник материалов (этап 4.1): вкладки, карточка материала, значения при температурах, Excel, покрытия.
(function () {
    const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    const fmt = v => (v == null || v === '') ? '—' : Number(v).toLocaleString('ru-RU', { maximumFractionDigits: 4 });
    const $ = id => document.getElementById(id);
    const getJSON = async (url, opts) => {
        const r = await fetch(url, opts);
        const d = await r.json().catch(() => ({}));
        if (!r.ok && !d.error) d.error = 'Ошибка ' + r.status;
        return d;
    };
    const post = (url, body) => getJSON(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}) });

    let currentId = null;

    // ------------------------------------------------------------ вкладки
    const PANES = {
        elements: ['paneElements'],
        alloys: ['paneAlloysHead', 'paneAlloys'],
        coatings: ['paneCoatings'],
        prov: ['provCard'],
    };
    window.catShowTab = function (tab) {
        Object.entries(PANES).forEach(([t, ids]) => ids.forEach(id => {
            const el = $(id);
            if (el) el.style.display = (t === tab) ? '' : 'none';
        }));
        document.querySelectorAll('.cat-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
        try { sessionStorage.setItem('catTab', tab); } catch (e) { /* без запоминания вкладки */ }
        if (tab === 'coatings') loadCoatings();
    };

    // ------------------------------------------------------------ покрытия
    async function loadCoatings() {
        const a = $('coatRegimes'), b = $('coatCatalog');
        const d = await getJSON('/assistant/catalog/coatings');
        if (d.error) {
            a.innerHTML = b.innerHTML = `<tr><td colspan="5" class="status-message">${esc(d.error)}</td></tr>`;
            return;
        }
        a.innerHTML = d.from_regimes.length ? d.from_regimes.map(r => {
            const action = r.in_catalog
                ? `<button class="btn-secondary" onclick="openCatalogCard(${r.material_id})">Открыть</button>`
                : `<button class="btn-secondary" data-name="${esc(r.name)}" onclick="catCreateCoating(this.dataset.name)">Добавить</button>`;
            return `<tr class="clickable-row" onclick="openCoatingCard(${r.ref_id})"><td>${esc(r.name)}${r.confirmed ? '' : '<span class="cat-badge cat-unver">не подтверждено</span>'}</td>
                <td style="text-align:right;">${r.regimes}</td><td style="text-align:right;">${r.articles}</td>
                <td style="font-size:0.8125rem;">${esc(r.methods.join(', ')) || '—'}</td>
                <td style="text-align:right;" onclick="event.stopPropagation()">${action}</td></tr>`;
        }).join('') : '<tr><td colspan="5" class="status-message">В режимах пока нет материалов покрытий</td></tr>';
        b.innerHTML = d.in_catalog.length ? d.in_catalog.map(m => `
            <tr class="clickable-row" onclick="openCatalogCard(${m.material_id})">
                <td>${esc(m.name)}</td><td style="font-size:0.8125rem;">${esc(m.composition_text || '')}</td>
                <td style="text-align:right;">${m.regimes != null ? m.regimes : '—'}</td>
                <td style="text-align:right;">${m.articles != null ? m.articles : '—'}</td>
                <td>${m.verified ? '<span class="cat-ok">проверено</span>' : '<span class="cat-warn">не проверено</span>'}</td></tr>`).join('')
            : '<tr><td colspan="5" class="status-message">Нет сплавов с видом «Покрытие». Откройте сведения сплава и выберите вид</td></tr>';
    }

    // ------------------------------------------------------------ карточка материала покрытия (этап 4.4)
    const rng = (r, unit) => r ? (r.min === r.max ? `${fmt(r.min)} ${unit}` : `${fmt(r.min)} – ${fmt(r.max)} ${unit}`) + ` <small>(значений: ${r.n})</small>` : '<span class="cat-warn">нет данных</span>';
    function wideDialog(on) {      // карточка покрытия (таблица режимов) шире карточки материала, обе шире стандартного окна
        const m = document.querySelector('#catDialog .modal');
        if (m) { m.style.maxWidth = '96vw'; m.style.width = on ? 'min(1500px, 96vw)' : 'min(1150px, 96vw)'; }
    }
    window.openCoatingCard = async function (refId) {
        wideDialog(true);
        $('catTitle').textContent = 'Материал покрытия';
        $('catBody').innerHTML = '<p class="status-message">Загрузка...</p>';
        openModal('catDialog');
        const d = await getJSON('/assistant/catalog/coating/' + refId);
        if (d.error) { $('catBody').innerHTML = `<p class="status-message">${esc(d.error)}</p>`; return; }
        const c = d.item;
        $('catTitle').innerHTML = `${esc(c.name)} <span class="cat-badge">покрытие</span>`;
        const list = (arr, k) => arr.length ? arr.map(x => `${esc(x[k])} (${x.regimes})`).join(', ') : '—';
        const regs = c.regimes.map(r => `<tr><td><a href="/assistant/regimes/data?regime=${Number(r.regime_id)}" target="_blank" rel="noopener">Карточка</a>${r.observation_count > 1 ? " (" + Number(r.observation_count) + " наблюд.)" : ""} · ${esc(r.source)}${r.page ? ', стр. ' + esc(r.page) : ''}</td><td>${esc(r.method) || '—'}</td>
            <td>${esc(r.substrate) || '—'}</td><td>${esc(r.layer)}</td><td style="text-align:right;">${r.porosity == null ? '—' : fmt(r.porosity)}</td>
            <td>${esc(r.porosity_kind)}</td><td>${esc(r.hardness) || '—'}</td><td>${esc(r.bond_strength) || '—'}</td>
            <td>${r.verified ? '<span class="cat-ok">проверен</span>' : '<span class="cat-warn">не проверен</span>'}</td></tr>`).join('');
        $('catBody').innerHTML = `
            ${c.warning ? `<p class="cat-warn" style="margin:0 0 10px;">${esc(c.warning)}</p>` : ''}
            <p style="margin:0 0 6px;"><b>Режимов:</b> ${c.regimes_count} &nbsp; <b>Статей:</b> ${c.articles_count}
              ${c.synonyms.length ? `<br><small>Другие названия: ${esc(c.synonyms.join(', '))}</small>` : ''}
              ${c.material_id ? `<br><button class="btn-secondary" onclick="openCatalogCard(${c.material_id})">Свойства материала (плотность, теплопроводность…)</button>` : ''}</p>
            <h4 style="margin:12px 0 4px;">Методы напыления</h4><p style="margin:0;">${list(c.methods, 'method')}</p>
            <h4 style="margin:12px 0 4px;">Основы</h4><p style="margin:0;">${list(c.substrates, 'substrate')}</p>
            <h4 style="margin:12px 0 4px;">Свойства покрытия по статьям</h4>
            <p style="margin:0;">Пористость: ${rng(c.ranges.porosity, '%')}<br>Твёрдость: ${rng(c.ranges.hardness_hv, 'HV')}<br>
            Прочность сцепления: ${rng(c.ranges.bond_strength_mpa, 'МПа')}</p>
            <h4 style="margin:12px 0 4px;">Статьи</h4>
            <p style="margin:0;">${c.articles.length ? c.articles.map(a => `${esc(a.title)} (${a.regimes})`).join('<br>') : '—'}</p>
            <h4 style="margin:12px 0 4px;">Все режимы</h4>
            <div class="table-wrapper"><table class="data-table" style="font-size:0.8125rem;"><thead><tr><th style="min-width:260px;">Источник</th><th>Метод</th><th>Основа</th><th>Слой</th>
            <th>Пористость, %</th><th>Вид</th><th>Твёрдость</th><th>Сцепление</th><th></th></tr></thead><tbody>${regs || '<tr><td colspan="9" class="status-message">Режимов нет</td></tr>'}</tbody></table></div>`;
    };

    window.catCreateCoating = function (name) {
        catShowTab('alloys');
        if (typeof openAlloyModal === 'function') {
            openAlloyModal();
            $('alloyName').value = name;
        }
    };

    // ------------------------------------------------------------ Excel
    window.catImportExcel = async function (input) {
        const box = $('catImportStatus');
        if (!input.files.length) return;
        const fd = new FormData();
        fd.append('file', input.files[0]);
        box.innerHTML = 'Загружаю...';
        try {
            const r = await fetch('/assistant/catalog/import', { method: 'POST', body: fd });
            const d = await r.json().catch(() => ({}));
            if (!r.ok || d.error) { box.innerHTML = `<span style="color:#b91c1c;">${esc(d.error || 'Ошибка ' + r.status)}</span>`; return; }
            const a = d.added;
            let html = `Загружено: элементов ${a.elements}, сплавов и порошков ${a.alloys}, значений при температурах ${a.values}.`;
            if (d.errors.length) {
                html += ` <span style="color:#b91c1c;">Не загружено строк: ${d.errors.length}.</span><ul>` +
                    d.errors.slice(0, 20).map(e => `<li>лист «${esc(e.sheet)}», строка ${e.row}: ${esc(e.error)}</li>`).join('') + '</ul>';
            }
            box.innerHTML = html;
            if (typeof loadAllMaterials === 'function') await loadAllMaterials();
        } catch (e) {
            box.innerHTML = `<span style="color:#b91c1c;">Не удалось загрузить: ${esc(e)}</span>`;
        } finally {
            input.value = '';
        }
    };

    // ------------------------------------------------------------ карточка материала
    function statusCell(ok, by, at) {
        return ok ? `<span class="cat-ok">проверено${by ? ', ' + esc(by) : ''}${at ? '<br><small>' + esc(at) + '</small>' : ''}</span>`
                  : '<span class="cat-warn">не проверено</span>';
    }

    // значок источника: по клику - статья и страница, GigaChat (требует проверки), ввод вручную и т. д.
    function srcBadge(info, text) {
        const cls = info.needs_check ? 'cat-unver' : '';
        return `<button type="button" class="cat-badge cat-src ${cls}" data-src="${esc(info.detail)}" data-label="${esc(info.label)}" ` +
            `data-check="${info.needs_check ? 1 : 0}" onclick="catShowSource(this)" title="Показать источник">${esc(info.label)}</button>` +
            (text ? ` <span style="font-size:0.8125rem;">${esc(text)}</span>` : '');
    }
    window.catShowSource = function (btn) {
        $('catSrcLabel').textContent = btn.dataset.label;
        $('catSrcText').textContent = btn.dataset.src;
        $('catSrcWarn').style.display = btn.dataset.check === '1' ? '' : 'none';
        openModal('catSrcDialog');
    };
    function whoName() {
        try { return localStorage.getItem('catWho') || ''; } catch (e) { return ''; }
    }
    window.catSetWho = function (v) {
        try { localStorage.setItem('catWho', v.trim()); } catch (e) { /* без запоминания */ }
    };

    function renderCard(c) {
        const e = c.extra, isAlloy = c.is_alloy;
        const kindOpts = Object.entries(c.kinds).filter(([k]) => isAlloy ? k !== 'element' : k === 'element')
            .map(([k, t]) => `<option value="${k}" ${k === e.kind ? 'selected' : ''}>${esc(t)}</option>`).join('');
        let html = `<div id="catMsg" class="status-message" style="text-align:left;display:none;"></div>`;
        const st = c.status;
        if (st && !st.verified) {
            html += `<div class="cat-alert">Не проверено: ${esc(st.unverified.join(', '))}.${st.gigachat ? ' Часть значений получена от GigaChat и требует проверки.' : ''} При расчёте будет предупреждение.</div>`;
        }
        html += `<div class="form-group" style="max-width:340px;"><label>Кто проверяет (запишется при подтверждении)</label>
            <input type="text" id="catWho" value="${esc(whoName())}" oninput="catSetWho(this.value)" placeholder="фамилия или инициалы"></div>`;

        html += `<div class="cat-sec">Сведения</div><div class="form-grid">
            <div class="form-group"><label>Вид</label><select id="catKind" ${isAlloy ? '' : 'disabled'}>${kindOpts}</select></div>
            <div class="form-group"><label>Фракция (для порошка)</label><input type="text" id="catFraction" value="${esc(e.fraction)}" placeholder="например, 40-100 мкм"></div>
            <div class="form-group"><label>Производитель</label><input type="text" id="catManuf" value="${esc(e.manufacturer)}"></div>
            <div class="form-group"><label>Примечание</label><input type="text" id="catNote" value="${esc(e.note)}"></div></div>
            <button class="btn-secondary" onclick="catSaveExtra(${c.material_id})">Сохранить сведения</button>`;
        if (c.ref) {
            html += `<p class="card-hint" style="margin-top:8px;">В общем справочнике названий: «${esc(c.ref.name)}». Режимов: ${c.stats.regimes}, статей: ${c.stats.articles}${c.stats.methods.length ? ', методы: ' + esc(c.stats.methods.join(', ')) : ''}.</p>`;
        }

        const askQ = encodeURIComponent('Найди плотность, теплопроводность, теплоёмкость, температуру плавления, КТР, твёрдость, модуль упругости и коэффициент Пуассона материала ' + c.name);
        html += `<div class="cat-sec">Основные свойства <a class="btn-secondary btn-sm" style="margin-left:10px;font-weight:400;" href="/assistant/?q=${askQ}" target="_blank">Найти с помощью ассистента</a></div><div class="table-wrapper"><table class="data-table"><thead><tr>
            <th>Свойство</th><th style="text-align:right;">Значение</th><th>Единицы</th><th>Условия</th><th>Источник</th><th>Статус</th><th></th></tr></thead><tbody>`;
        c.base.forEach(b => {
            const btn = (isAlloy || b.value == null) ? '' : `<button class="btn-secondary btn-sm" onclick="catVerBase(${c.material_id}, '${b.prop}', ${b.verified ? 'false' : 'true'})">${b.verified ? 'Снять' : 'Подтвердить'}</button>`;
            html += `<tr class="${(!b.verified && !isAlloy && b.value != null) ? 'cat-row-unver' : ''}"><td>${esc(b.title)}</td>
                <td style="text-align:right;">${fmt(b.value)}</td><td>${esc(b.unit)}</td><td>${esc(b.condition) || '—'}</td>
                <td>${srcBadge(b.source_info, b.source_info.cls === 'article' ? '' : '')}</td>
                <td>${isAlloy ? '<span class="card-hint">по составу</span>' : statusCell(b.verified, b.verified_by, b.verified_at)}</td><td style="text-align:right;">${btn}</td></tr>`;
        });
        html += '</tbody></table></div>';

        html += `<div class="cat-sec">Значения при температурах и другие свойства</div>
            <p class="card-hint">Здесь хранятся значения при разных температурах, а также модуль упругости и коэффициент Пуассона.</p>
            <div class="table-wrapper"><table class="data-table"><thead><tr><th>Свойство</th><th style="text-align:right;">Значение</th><th>Единицы</th>
            <th style="text-align:right;">Температура, °C</th><th>Условия</th><th>Источник</th><th>Статус</th><th></th></tr></thead><tbody>`;
        if (!c.values.length) html += '<tr><td colspan="8" class="status-message">Значений нет</td></tr>';
        c.values.forEach(v => {
            html += `<tr class="${v.verified ? '' : 'cat-row-unver'}"><td>${esc(v.title)}</td><td style="text-align:right;">${fmt(v.value)}</td>
                <td>${esc(v.unit)}</td><td style="text-align:right;">${v.temp_c == null ? '—' : fmt(v.temp_c)}</td><td>${esc(v.condition) || '—'}</td>
                <td>${srcBadge(v.source_info)}</td><td>${statusCell(v.verified, v.verified_by, v.verified_at)}</td>
                <td style="text-align:right;white-space:nowrap;">
                    <button class="btn-secondary btn-sm" onclick="catVerValue(${v.value_id}, ${v.verified ? 'false' : 'true'})">${v.verified ? 'Снять' : 'Подтвердить'}</button>
                    <button class="btn-secondary btn-sm" style="color:#b91c1c;border-color:#fca5a5;" onclick="catDelValue(${v.value_id})">Удалить</button></td></tr>`;
        });
        html += '</tbody></table></div>';
        const propOpts = Object.entries(c.props).map(([k, p]) => `<option value="${k}">${esc(p.title)}${p.unit ? ', ' + esc(p.unit) : ''}</option>`).join('');
        html += `<div class="cat-add">
            <div><label>Свойство</label><select id="catVProp">${propOpts}</select></div>
            <div><label>Значение</label><input type="text" id="catVValue" inputmode="decimal"></div>
            <div><label>Температура, °C</label><input type="text" id="catVTemp" inputmode="decimal" placeholder="если важна"></div>
            <div><label>Условия (если нет температуры) *</label><input type="text" id="catVCond" placeholder="состояние материала"></div>
            <div><label>Источник</label><input type="text" id="catVSrc" placeholder="по умолчанию: введено вручную"></div>
            <button class="btn-primary" onclick="catAddValue(${c.material_id})">Добавить</button></div>`;

        if (isAlloy) {
            html += `<div class="cat-sec">Состав</div><div class="table-wrapper"><table class="data-table"><thead><tr><th>Компонент</th><th style="text-align:right;width:160px;">Массовая доля, %</th></tr></thead><tbody>` +
                c.composition.map(x => `<tr><td>${esc(x.name)}</td><td style="text-align:right;">${fmt(x.percent)}</td></tr>`).join('') +
                `<tr><td><b>Сумма</b></td><td style="text-align:right;${Math.abs(c.composition_sum - 100) > 0.1 ? 'color:#b91c1c;' : ''}"><b>${fmt(c.composition_sum)}</b></td></tr></tbody></table></div>`;
        }
        return html;
    }

    function msg(text, bad) {
        const el = $('catMsg');
        if (el) { el.textContent = text || ''; el.style.display = text ? '' : 'none'; el.style.color = bad ? '#b91c1c' : '#15803d'; }
    }

    async function reloadCard() {
        const d = await getJSON('/assistant/catalog/' + currentId);
        if (d.error) { $('catBody').innerHTML = `<p class="status-message">${esc(d.error)}</p>`; return; }
        $('catTitle').innerHTML = `${esc(d.item.name)} <span class="cat-badge">${esc(d.item.kind_title)}</span>`;
        $('catBody').innerHTML = renderCard(d.item);
    }

    window.openCatalogCard = async function (id) {
        wideDialog(false);
        currentId = id;
        $('catBody').innerHTML = '<p class="status-message">Загрузка...</p>';
        openModal('catDialog');
        await reloadCard();
    };

    async function refreshLists() {
        if (typeof loadAllMaterials === 'function') await loadAllMaterials();
        if ($('paneCoatings') && $('paneCoatings').style.display !== 'none') loadCoatings();
    }

    window.catSaveExtra = async function (id) {
        const d = await post(`/assistant/catalog/${id}/extra`, {
            kind: $('catKind').value, fraction: $('catFraction').value,
            manufacturer: $('catManuf').value, note: $('catNote').value });
        if (d.error) { msg(d.error, true); return; }
        await reloadCard(); msg('Сведения сохранены');
        refreshLists();
    };

    window.catAddValue = async function (id) {
        const d = await post(`/assistant/catalog/${id}/values`, {
            prop: $('catVProp').value, value: $('catVValue').value, temp_c: $('catVTemp').value,
            condition: $('catVCond').value, source: $('catVSrc').value });
        if (d.error) { msg(d.error, true); return; }
        await reloadCard(); msg('Значение добавлено, пометка «не проверено»');
        refreshLists();
    };

    window.catDelValue = async function (vid) {
        if (!confirm('Удалить это значение?')) return;
        const d = await post(`/assistant/catalog/values/${vid}/delete`);
        if (d.error) { msg(d.error, true); return; }
        await reloadCard();
        refreshLists();
    };

    window.catVerValue = async function (vid, v) {
        const d = await post(`/assistant/catalog/values/${vid}/verify`, { verified: v, by: whoName() });
        if (d.error) { msg(d.error, true); return; }
        await reloadCard();
        refreshLists();
    };

    window.catVerBase = async function (id, prop, v) {
        const d = await post(`/assistant/materials/${id}/verify`, { verified: v, field: prop, by: whoName() });
        if (d.error) { msg(d.error, true); return; }
        await reloadCard();
        refreshLists();
    };

    // ------------------------------------------------------------ метки вида в таблице сплавов
    function markUnverified(row, m) {
        if (!row) return;
        const cell = row.children[1];
        if (!m.verified) {
            row.classList.add('cat-row-unver');
            if (cell && !cell.querySelector('.cat-unver')) {
                cell.insertAdjacentHTML('beforeend', `<span class="cat-badge cat-unver" title="${esc(m.unverified_props.join(', '))}">${m.gigachat ? 'GigaChat, не проверено' : 'не проверено'}</span>`);
            }
        }
    }
    async function decorateElements() {
        const d = await getJSON('/assistant/catalog/list?tab=element');
        if (d.error || !d.items) return;
        d.items.forEach(m => markUnverified(document.querySelector(`tr[data-material-id="${m.material_id}"]`), m));
    }
    async function decorateAlloys() {
        const d = await getJSON('/assistant/catalog/list?tab=alloy');
        if (d.error || !d.items) return;
        d.items.forEach(m => {
            const row = document.querySelector(`tr[data-alloy-id="${m.material_id}"]`);
            if (!row || row.querySelector('.cat-badge')) return;
            markUnverified(row, m);
            const cell = row.children[1];
            if (cell && m.kind !== 'alloy') cell.insertAdjacentHTML('beforeend', `<span class="cat-badge">${esc(m.kind_title)}</span>`);
            if (cell && m.manufacturer) cell.insertAdjacentHTML('beforeend', `<span class="card-hint" style="margin-left:6px;">${esc(m.fraction)} ${esc(m.manufacturer)}</span>`);
        });
    }
    if (typeof window.renderMaterialsTable === 'function') {
        const origEl = window.renderMaterialsTable;
        window.renderMaterialsTable = function () { origEl.apply(this, arguments); decorateElements(); };
    }
    if (typeof window.renderAlloysTable === 'function') {
        const orig = window.renderAlloysTable;
        window.renderAlloysTable = function () { orig.apply(this, arguments); decorateAlloys(); };
    }

    document.addEventListener('DOMContentLoaded', () => {
        let tab = 'elements';
        try { tab = sessionStorage.getItem('catTab') || tab; } catch (e) { /* ok */ }
        if (!PANES[tab]) tab = 'elements';
        catShowTab(tab);
    });
})();
