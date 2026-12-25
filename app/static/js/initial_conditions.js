let materialsList = [];

function getMaterialOptions(selectedId = null) {
    if (materialsList.length === 0) {
        return '<option value="">Материалы не загружены</option>';
    }
    let options = '<option value="">-- Выберите материал --</option>';
    materialsList.forEach(m => {
        const selected = (selectedId === m.material_id) ? 'selected' : '';
        options += `<option value="${m.material_id}" ${selected}>${escapeHtml(m.name)}</option>`;
    });
    return options;
}

function getMaterialOptionsWithSelected(selectedId) {
    return getMaterialOptions(selectedId);
}

// ================= ДИНАМИЧЕСКИЕ СТРОКИ =================
function addDynamicRow(containerId, fields, defaults = {}) {
    const container = document.getElementById(containerId);
    if (!container) return;
    const index = container.querySelectorAll('.dynamic-row').length;
    const row = document.createElement('div');
    row.className = 'dynamic-row';

    let html = '';
    fields.forEach(field => {
        const defaultValue = defaults[field] || '';
        const nameAttr = `${containerId.split('-')[0]}[${index}].${field}`;
        html += `<input type="${field === 'name' ? 'text' : 'number'}" 
                        step="${field === 'name' ? '1' : 'any'}"
                        name="${nameAttr}" 
                        placeholder="${field}" 
                        value="${defaultValue}" 
                        required>`;
    });
    html += `<button type="button" class="btn-remove" onclick="removeRow(this)">✕</button>`;

    row.innerHTML = html;
    container.appendChild(row);
    updateRemoveButtons(containerId);
}

function addTempRow() {
    const container = document.getElementById('initial-temps-list');
    if (!container) return;
    const index = container.querySelectorAll('.dynamic-row').length;
    const row = document.createElement('div');
    row.className = 'dynamic-row';
    row.innerHTML = `
        <select name="initial_temps[${index}].material_id" style="flex:1;">
            ${getMaterialOptions()}
        </select>
        <input type="number" step="any" name="initial_temps[${index}].value" placeholder="T, °C" required>
        <button type="button" class="btn-remove" onclick="removeRow(this)">✕</button>
    `;
    container.appendChild(row);
    updateRemoveButtons('initial-temps-list');
}

function addEiRow(selectedId = '', value = '') {
    const container = document.getElementById('ei-values-list');
    if (!container) return;
    const index = container.querySelectorAll('.dynamic-row').length;
    const row = document.createElement('div');
    row.className = 'dynamic-row';
    row.style.flexWrap = 'wrap';
    row.innerHTML = `
        <select name="ei_values[${index}].material_id" style="flex:2;" onchange="fillEiFromCatalog(this)">
            ${getMaterialOptions(selectedId)}
        </select>
        <input type="number" step="any" name="ei_values[${index}].value" placeholder="Ei, МПа" value="${value}" style="flex:1;">
        <button type="button" class="btn-remove" onclick="removeRow(this)">✕</button>
        <div class="ei-hint" style="flex-basis:100%; font-size:0.75rem; color:var(--text-muted);"></div>
    `;
    container.appendChild(row);
    updateRemoveButtons('ei-values-list');
    if (selectedId) fillEiFromCatalog(row.querySelector('select'), true);
}

// ===== Модуль упругости и коэффициент Пуассона из справочника материалов =====
let elasticCatalog = null;
async function loadElasticCatalog() {
    if (elasticCatalog) return elasticCatalog;
    elasticCatalog = {};
    try {
        const r = await fetch('/assistant/materials/provenance');
        const d = await r.json();
        (d.items || []).forEach(m => { elasticCatalog[m.material_id] = m.elastic || {}; });
    } catch (e) { /* без справочника форма работает как раньше */ }
    return elasticCatalog;
}

async function fillEiFromCatalog(select, keepValue) {
    const row = select.closest('.dynamic-row');
    const hint = row.querySelector('.ei-hint');
    const input = row.querySelector('input[type="number"]');
    const id = select.value;
    if (!id) { hint.textContent = ''; return; }
    const info = (await loadElasticCatalog())[id] || {};
    const e = info.elastic_modulus, nu = info.poisson;
    const mark = x => (x.verified ? 'проверено' : 'не проверено') + (x.source ? ', ' + x.source : '');
    const parts = [];
    if (e) {
        if (!(keepValue && input.value !== '')) input.value = +(e.value * 1000).toFixed(3);   // ГПа -> МПа
        parts.push('E = ' + e.value + ' ГПа (' + mark(e) + ')');
    } else {
        parts.push('модуля упругости в справочнике нет');
    }
    if (nu) {
        const nuInput = document.querySelector('input[name="elasticity.nu"]');
        if (nuInput && nuInput.value === '') nuInput.value = nu.value;
        parts.push('ν = ' + nu.value + ' (' + mark(nu) + ')');
    } else {
        parts.push('коэффициента Пуассона в справочнике нет');
    }
    hint.innerHTML = escapeHtml(parts.join('; ')) + ((!e || !nu)
        ? ' · <a href="/assistant" target="_blank">найти с помощью ассистента</a>' : '');
}

function removeRow(btn) {
    const row = btn.closest('.dynamic-row');
    const container = row.parentElement;
    row.remove();
    updateRemoveButtons(container.id);
}

function updateRemoveButtons(containerId) {
    const container = document.getElementById(containerId);
    if (!container) return;
    const rows = container.querySelectorAll('.dynamic-row');
    rows.forEach(row => {
        const btn = row.querySelector('.btn-remove');
        if (btn) btn.style.display = rows.length > 1 ? 'block' : 'none';
    });
}

// ================= СОЗДАНИЕ НАБОРА =================
async function createIC(e) {
    e.preventDefault();
    const form = e.target;
    const formData = new FormData(form);

    const payload = {
        name: formData.get('name'),
        time_parameters: {},
        potential_flow: {},
        construction: {},
        elasticity: {},
        stress_output: {},
        boundaries: [],
        initial_temps: [],
        chords: [],
        ei_values: [],
        gas_flow_params: {},
        material_properties: {},
        gas_properties: {}
    };

    function setNested(obj, path, value) {
        const parts = path.split('.');
        let current = obj;
        for (let i = 0; i < parts.length - 1; i++) {
            if (!current[parts[i]]) current[parts[i]] = {};
            current = current[parts[i]];
        }
        const key = parts[parts.length - 1];
        current[key] = isNaN(value) ? value : parseFloat(value);
    }

    for (const [key, value] of formData.entries()) {
        if (key === 'name') continue;
        const arrayMatch = key.match(/^([a-z_]+)\[(\d+)\]\.([a-z_]+)$/);
        if (arrayMatch) {
            const [, arrayName, idx, field] = arrayMatch;
            const index = parseInt(idx);
            if (!payload[arrayName][index]) payload[arrayName][index] = {};
            payload[arrayName][index][field] = isNaN(value) ? value : parseFloat(value);
        } else if (key.startsWith('gas_flow')) {
            setNested(payload.gas_flow_params, key.replace('gas_flow.', ''), value);
        } else if (key.startsWith('material_props')) {
            setNested(payload.material_properties, key.replace('material_props.', ''), value);
        } else if (key.startsWith('gas_props')) {
            setNested(payload.gas_properties, key.replace('gas_props.', ''), value);
        } else {
            setNested(payload, key, value);
        }
    }

    ['boundaries', 'initial_temps', 'chords'].forEach(key => {
        payload[key] = payload[key].filter(item => item && Object.keys(item).length);
    });

    const eiRows = document.querySelectorAll('#ei-values-list .dynamic-row');
    eiRows.forEach(row => {
        const select = row.querySelector('select');
        const input = row.querySelector('input[type="number"]');
        if (select && select.value && input && input.value) {
            payload.ei_values.push({
                material_id: parseInt(select.value),
                value: parseFloat(input.value)
            });
        }
    });

    try {
        const res = await fetch('/initial-conditions/create', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (res.ok) {
            location.reload();
        } else {
            alert('Ошибка: ' + JSON.stringify(data.error || 'Неизвестная'));
        }
    } catch (err) {
        alert('Ошибка сети: ' + err.message);
    }
}

// ================= РЕДАКТИРОВАНИЕ НАБОРА =================
async function editIC(id) {
    try {
        const res = await fetch(`/initial-conditions/api/${id}`);
        if (!res.ok) throw new Error('Ошибка загрузки');
        const data = await res.json();

        // Заполнение базовых полей
        const form = document.getElementById('icForm');
        form.querySelector('input[name="name"]').value = data.name;
        form.querySelector('input[name="time_parameters.time"]').value = data.time_parameters.time;
        form.querySelector('input[name="time_parameters.dt"]').value = data.time_parameters.dt;
        form.querySelector('input[name="time_parameters.nbT"]').value = data.time_parameters.nbT;
        form.querySelector('input[name="time_parameters.Nplot"]').value = data.time_parameters.Nplot;
        form.querySelector('input[name="potential_flow.beta"]').value = data.potential_flow.beta;
        form.querySelector('input[name="potential_flow.B"]').value = data.potential_flow.B;
        form.querySelector('input[name="construction.NC"]').value = data.construction.NC;
        form.querySelector('input[name="construction.NSp"]').value = data.construction.NSp;
        form.querySelector('input[name="construction.NSm"]').value = data.construction.NSm;
        form.querySelector('input[name="construction.NSpn"]').value = data.construction.NSpn;
        form.querySelector('input[name="construction.NSpm"]').value = data.construction.NSpm;
        form.querySelector('input[name="elasticity.b"]').value = data.elasticity.b;
        form.querySelector('input[name="elasticity.nu"]').value = data.elasticity.nu;
        form.querySelector('input[name="elasticity.KLT"]').value = data.elasticity.KLT;
        form.querySelector('input[name="stress_output.coef"]').value = data.stress_output.coef;
        form.querySelector('input[name="stress_output.delt"]').value = data.stress_output.delt;
        form.querySelector('input[name="stress_output.Npt"]').value = data.stress_output.Npt;

        if (data.gas_flow_params) {
            form.querySelector('input[name="gas_flow.Tgas"]').value = data.gas_flow_params.Tgas || 673;
            form.querySelector('input[name="gas_flow.Tcool"]').value = data.gas_flow_params.Tcool || 1223;
            form.querySelector('input[name="gas_flow.U0"]').value = data.gas_flow_params.U0 || 1;
            form.querySelector('input[name="gas_flow.beta"]').value = data.gas_flow_params.beta || -10;
            form.querySelector('input[name="gas_flow.Press0"]').value = data.gas_flow_params.Press0 || 1.5e6;
            form.querySelector('input[name="gas_flow.houter"]').value = data.gas_flow_params.houter || 15000;
            form.querySelector('input[name="gas_flow.hinner"]').value = data.gas_flow_params.hinner || 15;
        }
        if (data.material_properties) {
            form.querySelector('input[name="material_props.rhosteel"]').value = data.material_properties.rhosteel || 8200;
            form.querySelector('input[name="material_props.cpsteel"]').value = data.material_properties.cpsteel || 500;
            form.querySelector('input[name="material_props.ksteel"]').value = data.material_properties.ksteel || 90.5;
        }
        if (data.gas_properties) {
            form.querySelector('input[name="gas_props.Rgas"]').value = data.gas_properties.Rgas || 287;
            form.querySelector('input[name="gas_props.cpgas"]').value = data.gas_properties.cpgas || 1150;
            form.querySelector('input[name="gas_props.kgas"]').value = data.gas_properties.kgas || 0.08;
        }

        // Заполнение динамических списков
        function fillDynamicList(containerId, items, fieldMapping) {
            const container = document.getElementById(containerId);
            container.innerHTML = '';
            items.forEach((item, idx) => {
                const row = document.createElement('div');
                row.className = 'dynamic-row';
                let html = '';
                for (const [key, cfg] of Object.entries(fieldMapping)) {
                    const inputValue = item[cfg.field] ?? '';
                    html += `<input type="${cfg.type}" step="${cfg.step}" 
                                   name="${containerId.split('-')[0]}[${idx}].${key}" 
                                   value="${inputValue}" 
                                   placeholder="${cfg.placeholder}" 
                                   ${cfg.required ? 'required' : ''}>`;
                }
                html += `<button type="button" class="btn-remove" onclick="removeRow(this)">✕</button>`;
                row.innerHTML = html;
                container.appendChild(row);
            });
            updateRemoveButtons(containerId);
        }

        fillDynamicList('boundaries-list', data.boundaries, {
            name: {type: 'text', step: '1', placeholder: 'Имя', required: true, field: 'name'},
            value: {type: 'number', step: 'any', placeholder: 'Значение', required: true, field: 'value'}
        });
        fillDynamicList('chords-list', data.chords, {
            name: {type: 'text', step: '1', placeholder: 'Имя', required: true, field: 'name'},
            value: {type: 'number', step: 'any', placeholder: 'Значение', required: true, field: 'value'}
        });

        const initTempsContainer = document.getElementById('initial-temps-list');
        initTempsContainer.innerHTML = '';
        data.initial_temps.forEach((t, idx) => {
            const row = document.createElement('div');
            row.className = 'dynamic-row';
            row.innerHTML = `
                <select name="initial_temps[${idx}].material_id">
                    ${getMaterialOptions(t.material_id)}
                </select>
                <input type="number" step="any" name="initial_temps[${idx}].value" value="${t.value}" placeholder="T, °C" required>
                <button type="button" class="btn-remove" onclick="removeRow(this)">✕</button>
            `;
            initTempsContainer.appendChild(row);
        });
        updateRemoveButtons('initial-temps-list');

        const eiContainer = document.getElementById('ei-values-list');
        eiContainer.innerHTML = '';
        if (data.ei_values && data.ei_values.length) {
            data.ei_values.forEach((ei, idx) => {
                const row = document.createElement('div');
                row.className = 'dynamic-row';
                row.innerHTML = `
                    <select name="ei_values[${idx}].material_id" style="flex:2;">
                        ${getMaterialOptions(ei.material_id)}
                    </select>
                    <input type="number" step="any" name="ei_values[${idx}].value" value="${ei.value}" placeholder="Ei, МПа" style="flex:1;">
                    <button type="button" class="btn-remove" onclick="removeRow(this)">✕</button>
                `;
                eiContainer.appendChild(row);
            });
        } else {
            addEiRow();
        }
        updateRemoveButtons('ei-values-list');

        form.dataset.editId = id;
        const submitBtn = form.querySelector('button[type="submit"]');
        submitBtn.textContent = 'Обновить набор';
        form.onsubmit = (e) => updateIC(e, id);

        form.scrollIntoView({ behavior: 'smooth' });
    } catch (err) {
        alert('Ошибка загрузки данных: ' + err.message);
    }
}

async function updateIC(e, id) {
    e.preventDefault();
    const form = e.target;
    const formData = new FormData(form);

    const payload = {
        name: formData.get('name'),
        time_parameters: {},
        potential_flow: {},
        construction: {},
        elasticity: {},
        stress_output: {},
        boundaries: [],
        initial_temps: [],
        chords: [],
        ei_values: [],
        gas_flow_params: {},
        material_properties: {},
        gas_properties: {}
    };

    function setNested(obj, path, value) {
        const parts = path.split('.');
        let current = obj;
        for (let i = 0; i < parts.length - 1; i++) {
            if (!current[parts[i]]) current[parts[i]] = {};
            current = current[parts[i]];
        }
        const key = parts[parts.length - 1];
        current[key] = isNaN(value) ? value : parseFloat(value);
    }

    for (const [key, value] of formData.entries()) {
        if (key === 'name') continue;
        const arrayMatch = key.match(/^([a-z_]+)\[(\d+)\]\.([a-z_]+)$/);
        if (arrayMatch) {
            const [, arrayName, idx, field] = arrayMatch;
            const index = parseInt(idx);
            if (!payload[arrayName][index]) payload[arrayName][index] = {};
            payload[arrayName][index][field] = isNaN(value) ? value : parseFloat(value);
        } else if (key.startsWith('gas_flow')) {
            setNested(payload.gas_flow_params, key.replace('gas_flow.', ''), value);
        } else if (key.startsWith('material_props')) {
            setNested(payload.material_properties, key.replace('material_props.', ''), value);
        } else if (key.startsWith('gas_props')) {
            setNested(payload.gas_properties, key.replace('gas_props.', ''), value);
        } else {
            setNested(payload, key, value);
        }
    }

    ['boundaries', 'initial_temps', 'chords', 'ei_values'].forEach(key => {
        if (payload[key]) payload[key] = payload[key].filter(item => item && Object.keys(item).length);
    });

    const eiRows = document.querySelectorAll('#ei-values-list .dynamic-row');
    payload.ei_values = [];
    eiRows.forEach(row => {
        const select = row.querySelector('select');
        const input = row.querySelector('input[type="number"]');
        if (select && select.value && input && input.value) {
            payload.ei_values.push({
                material_id: parseInt(select.value),
                value: parseFloat(input.value)
            });
        }
    });

    try {
        const res = await fetch(`/initial-conditions/api/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (res.ok) {
            location.reload();
        } else {
            const err = await res.json();
            alert('Ошибка: ' + JSON.stringify(err.error));
        }
    } catch (err) {
        alert('Ошибка сети: ' + err.message);
    }
}

// ================= ЗАГРУЗКА СПИСКА НАБОРОВ =================
async function loadICsTable() {
    const tbody = document.getElementById('icTableBody');
    try {
        const res = await fetch('/initial-conditions/api/list');
        if (!res.ok) throw new Error('Ошибка загрузки');
        const ics = await res.json();
        if (ics.length === 0) {
            tbody.innerHTML = '<tr><td colspan="3" class="text-center">Наборы не найдены</td></tr>';
        } else {
            tbody.innerHTML = ics.map(ic => `
                <tr>
                    <td>${ic.initial_conditions_id}</td>
                    <td>${escapeHtml(ic.name)}</td>
                    <td>
                        <button class="btn-edit" onclick="editIC(${ic.initial_conditions_id})">Редактировать</button>
                        <button class="btn-delete" onclick="deleteIC(${ic.initial_conditions_id})">Удалить</button>
                    </td>
                </tr>
            `).join('');
        }
    } catch (e) {
        tbody.innerHTML = '<tr><td colspan="3" class="text-center" style="color:#ef4444">Ошибка загрузки</td></tr>';
        console.error(e);
    }
}

async function deleteIC(id) {
    if (!confirm('Удалить этот набор начальных условий?')) return;
    try {
        const res = await fetch(`/initial-conditions/${id}`, { method: 'DELETE' });
        if (res.ok) {
            location.reload();
        } else {
            alert('Ошибка удаления');
        }
    } catch (e) {
        alert('Ошибка: ' + e.message);
    }
}


// ================= ОБНОВЛЕНИЕ ВЫПАДАЮЩИХ СПИСКОВ =================
function refreshMaterialSelects() {
    document.querySelectorAll('#initial-temps-list select[name*="material_id"]').forEach(select => {
        const selectedValue = select.value;
        select.innerHTML = getMaterialOptions(selectedValue);
    });
    document.querySelectorAll('#ei-values-list select[name*="material_id"]').forEach(select => {
        const selectedValue = select.value;
        select.innerHTML = getMaterialOptions(selectedValue);
    });
}

async function loadMaterialsForIC() {
    try {
        const [elementsRes, alloysRes] = await Promise.all([
            fetch('/api/elements'),
            fetch('/api/alloys')
        ]);
        const elements = elementsRes.ok ? await elementsRes.json() : [];
        const alloys = alloysRes.ok ? await alloysRes.json() : [];
        materialsList = [...elements, ...alloys];

        refreshMaterialSelects();
    } catch (e) {
        console.error('Ошибка загрузки материалов:', e);
        materialsList = [];
    }
}

// ================= ИНИЦИАЛИЗАЦИЯ =================
document.addEventListener('DOMContentLoaded', async () => {
    await loadMaterialsForIC();
    await loadICsTable();

    ['boundaries-list', 'chords-list', 'initial-temps-list', 'ei-values-list'].forEach(id => {
        updateRemoveButtons(id);
        if (id === 'ei-values-list') addEiRow();
    });

    const form = document.getElementById('icForm');
    if (form) form.onsubmit = createIC;
});

function escapeHtml(text) {
    if (!text) return '';
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}