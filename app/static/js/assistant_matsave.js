// Сохранение характеристик материала из ответа ассистента (этап 4.3): окно проверки со значениями, единицами,
// температурой, условиями и источником; при совпадении с уже сохранённым значением - выбор, что оставить.
(function () {
    const esc = s => (typeof escapeHtml === 'function') ? escapeHtml(String(s == null ? '' : s))
        : String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
    const $ = id => document.getElementById(id);
    let data = null;
    let conflicts = {};      // индекс строки -> описание совпадения

    const fmt = v => (v == null || v === '') ? '—' : Number(v).toLocaleString('ru-RU', { maximumFractionDigits: 6 });
    const unitOf = r => r.unit ? ' ' + r.unit : '';

    function rowsPayload(withDecisions) {
        const rows = [];
        document.querySelectorAll('.mat-ck').forEach(ck => {
            if (!ck.checked) return;
            const i = +ck.dataset.i;
            const src = data.rows[i];
            const v = parseFloat(String(document.querySelector(`.mat-val[data-i="${i}"]`).value).replace(',', '.'));
            if (isNaN(v)) return;
            const t = String(document.querySelector(`.mat-temp[data-i="${i}"]`).value).trim().replace(',', '.');
            const row = { field: src.field, value: v, temp_c: t === '' ? null : parseFloat(t),
                          condition: document.querySelector(`.mat-cond[data-i="${i}"]`).value.trim(),
                          source: (pg => (pg && !/стр\./.test(src.source || '') && /^Статья/.test(src.source || '')) ? src.source + ', стр. ' + pg : src.source)(((document.querySelector(`.mat-page[data-i="${i}"]`) || {}).value || '').trim()), doc_id: src.doc_id || '',
                          page: (document.querySelector(`.mat-page[data-i="${i}"]`) || {}).value ? document.querySelector(`.mat-page[data-i="${i}"]`).value.trim() : '', _i: i };
            if (withDecisions) {
                const ch = document.querySelector(`input[name="dec${i}"]:checked`);
                if (ch) row.decision = ch.value;
            }
            rows.push(row);
        });
        return rows;
    }

    function conflictBox(i, c, newRow) {
        const old = c.conflict;
        const who = old.source_info ? old.source_info.label : '';
        return `<tr class="mat-conf" data-i="${i}"><td></td><td colspan="6" style="background:#fffbeb;font-size:0.8125rem;">
            <b>Такое значение уже есть.</b> В базе: ${fmt(old.value)}${old.unit ? ' ' + esc(old.unit) : ''}
            (${esc(old.source)}${old.condition ? ', ' + esc(old.condition) : ''}, ${old.verified ? 'проверено' : 'не проверено'}).
            Новое: ${fmt(newRow.value)}${unitOf(newRow)} (${esc(newRow.source)}).
            ${old.same ? '<br>Значения совпадают, повторно сохранять не нужно.' : `<br>
            <label><input type="radio" name="dec${i}" value="replace"> заменить</label>
            <label style="margin-left:12px;"><input type="radio" name="dec${i}" value="both"> сохранить оба</label>
            <label style="margin-left:12px;"><input type="radio" name="dec${i}" value="skip"> не сохранять</label>`}
        </td></tr>`;
    }

    function renderConflicts() {
        document.querySelectorAll('.mat-conf').forEach(e => e.remove());
        Object.entries(conflicts).forEach(([i, c]) => {
            if (!c || !c.conflict) return;
            const anchor = document.querySelector(`.mat-ck[data-i="${i}"]`);
            if (!anchor) return;
            anchor.closest('tr').insertAdjacentHTML('afterend', conflictBox(i, c, data.rows[i]));
        });
    }

    async function checkConflicts() {
        conflicts = {};
        const target = $('matTarget').value;
        if (!target) { renderConflicts(); return; }
        const rows = rowsPayload(false);
        if (!rows.length) { renderConflicts(); return; }
        try {
            const r = await fetch('/assistant/catalog/conflicts', { method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ material_id: +target, rows }) });
            const d = await r.json();
            (d.conflicts || []).forEach((c, k) => { conflicts[rows[k]._i] = c; });
        } catch (e) { /* без проверки совпадений: сервер всё равно спросит при записи */ }
        renderConflicts();
    }

    // Сообщение в окне с кнопками «Повторить» и «Закрыть» (раньше при ошибке окно нельзя было закрыть кнопкой)
    function fail(body, text, retry) {
        body.className = 'status-message';
        body.innerHTML = `<p>${esc(text)}</p><div style="display:flex; gap:8px; justify-content:center;">
            ${retry ? '<button class="btn-secondary" onclick="openMatSave()">Повторить</button>' : ''}
            <button class="btn-secondary" onclick="document.getElementById('matDialog').close()">Закрыть</button></div>`;
    }

    window.openMatSave = async function () {
        if (typeof lastResult === 'undefined' || !lastResult) return;
        const dlg = $('matDialog'), body = $('matBody');
        $('matActions').style.display = 'none';
        body.className = 'status-message';
        body.textContent = 'Ищу в ответе характеристики материала...';
        if (!dlg.open) dlg.showModal();
        try {
            const resp = await fetch('/assistant/materials/extract', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ question: lastResult.question, answer: lastResult.answer,
                                       sources: lastResult.sources, general: lastResult.general }) });
            const d = await resp.json();
            if (d.error || d.needs_key) { fail(body, d.error || d.answer, true); return; }
            if (!d.rows.length) { fail(body, 'В этом ответе нет числовых характеристик материала, которые можно записать.', false); return; }
            data = d;
            const opts = '<option value="">Новый материал</option>' + d.materials.map(m =>
                `<option value="${m.material_id}" ${m.material_id === d.matched_id ? 'selected' : ''}>${esc(m.name)}</option>`).join('');
            const types = d.types.map(t => `<option>${esc(t)}</option>`).join('');
            const rows = d.rows.map((r, i) => `<tr>
                <td><input type="checkbox" class="mat-ck" data-i="${i}" checked></td>
                <td>${esc(r.title || r.label)}</td>
                <td style="white-space:nowrap;"><input type="text" class="mat-val" data-i="${i}" value="${r.value}" style="width:90px;"> ${esc(r.unit)}</td>
                <td><input type="text" class="mat-temp" data-i="${i}" value="${r.temp_c == null ? '' : r.temp_c}" placeholder="°C" style="width:64px;"></td>
                <td><input type="text" class="mat-cond" data-i="${i}" value="${esc(r.condition)}" placeholder="например, при 20 °C" style="width:150px;"></td>
                <td><input type="text" class="mat-page" data-i="${i}" value="${esc(r.page || '')}" placeholder="№" style="width:52px;"></td>
                <td style="font-size:0.75rem; color:var(--text-muted);">${esc(r.source)}${r.suspicious ? '<br><span style="color:#b45309;">⚠ ' + esc(r.suspicious) + '</span>' : ''}</td></tr>`).join('');
            body.className = '';
            body.innerHTML = `
              <div style="display:flex; gap:10px; flex-wrap:wrap; margin:10px 0;">
                <label style="flex:1; min-width:200px;">Материал<br><select id="matTarget" style="width:100%;">${opts}</select></label>
                <label id="matNewBox" style="flex:1; min-width:200px;">Новый: название и тип<br>
                  <input id="matNewName" value="${esc(d.material_guess || '')}" style="width:58%;">
                  <select id="matNewType" style="width:40%;">${types}</select></label>
              </div>
              <table class="data-table"><thead><tr><th></th><th>Свойство</th><th>Значение</th><th>Темп., °C</th><th>Условия *</th><th>Стр.</th><th>Источник</th></tr></thead><tbody>${rows}</tbody></table>
              <p style="font-size:0.8125rem; color:var(--text-muted); margin:10px 0 0;">Единицы приведены к основным. Условия обязательны: температура или состояние материала. Значения запишутся с источником и пометкой «не проверено», подтвердить их можно в разделе «Материалы».${d.general ? ' <b>Ответ получен из общих знаний GigaChat, значения требуют проверки.</b>' : ''}</p>
              <div id="matMsg" style="margin-top:8px; font-size:0.875rem;"></div>`;
            $('matTarget').onchange = () => { $('matNewBox').style.display = $('matTarget').value ? 'none' : 'block'; checkConflicts(); };
            document.querySelectorAll('.mat-val, .mat-temp, .mat-cond, .mat-ck').forEach(el => el.addEventListener('change', checkConflicts));
            let typingTimer = null;       // совпадение пересчитывается и во время набора, не только после выхода из поля
            document.querySelectorAll('.mat-val, .mat-temp, .mat-cond').forEach(el => el.addEventListener('input', () => {
                clearTimeout(typingTimer);
                typingTimer = setTimeout(checkConflicts, 400);
            }));
            $('matNewBox').style.display = $('matTarget').value ? 'none' : 'block';
            $('matActions').style.display = 'flex';
            conflicts = {};
            (d.conflicts || []).forEach(c => { if (c && c.conflict) conflicts[c.index] = c; });
            renderConflicts();
        } catch (e) { fail(body, 'Ошибка запроса: ' + e, true); }
    };

    window.matTargetChanged = function () { $('matNewBox').style.display = $('matTarget').value ? 'none' : 'block'; };

    window.matSave = async function () {
        const msg = $('matMsg');
        msg.style.color = '';
        const rows = rowsPayload(true);
        if (!rows.length) { msg.textContent = 'Отметьте хотя бы одно значение.'; return; }
        const target = $('matTarget').value;
        const payload = { rows, general: data.general };
        if (target) payload.material_id = +target;
        else payload.new = { name: $('matNewName').value.trim(), type: $('matNewType').value };
        const resp = await fetch('/assistant/materials/save', { method: 'POST',
            headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
        const d = await resp.json();
        if (d.needs_decision) {
            d.conflicts.forEach(c => { conflicts[rows[c.index]._i] = { conflict: c.conflict, index: rows[c.index]._i }; });
            renderConflicts();
            msg.style.color = '#b91c1c';
            msg.textContent = 'Для выделенных значений выберите: заменить, сохранить оба или не сохранять.';
            return;
        }
        if (d.error) { msg.style.color = '#b91c1c'; msg.textContent = d.error; return; }
        $('matDialog').close();
        const det = d.detail || {};
        const extra = [det.both ? `оба значения: ${det.both}` : '', det.replaced ? `заменено: ${det.replaced}` : '',
                       det.skipped ? `пропущено: ${det.skipped}` : '', det.same ? `уже были: ${det.same}` : ''].filter(Boolean).join(', ');
        if (typeof setActionStatus === 'function') setActionStatus(`Записано в «${d.material}»: ${d.saved}${extra ? ' (' + extra + ')' : ''}`);
    };
})();
