'use strict';

const byId = id => document.getElementById(id);
const choices = Array.from(document.querySelectorAll('[data-label]'));
const statuses = {
    verified: 'Подтверждено',
    weak: 'Частичное совпадение',
    mismatch: 'Расхождение',
    unverified: 'Связь не подтверждена',
    match: 'Одно состояние',
    no_match: 'Разные состояния',
    unknown: 'Недостаточно данных',
};
const comparisonQuestions = {
    same_state: 'Показывают ли два кадра одно состояние?',
    same_account: 'Принадлежат ли списки чатов на двух кадрах одной учётной записи?',
};
const appTypes = {sheet: 'Лист', playback: 'Сеанс показа', live_scene: 'Живая сцена'};
const errors = {
    calibration_local_owner_only: 'Ключ ответов открывается через локальный интерфейс Koan.',
    calibration_subject_gone: 'Исходное наблюдение больше недоступно.',
    calibration_labels_insufficient: 'Для черновика пока недостаточно ответов в каждом классе.',
    calibration_precision_target_missing: 'Цель точности в политике калибровки ещё не задана.',
    calibration_precision_target_unmet: 'Ни один из проверенных порогов не достиг цели точности.',
    calibration_key_unavailable: 'Хранилище ключа ответов недоступно.',
};

let current, measures, generation = 0;

async function api(action, parameters, options) {
    const query = new URLSearchParams(parameters);
    const response = await fetch('/calibration/' + action + '?' + query, options);
    const value = await response.json();
    if (!response.ok) throw new Error(value.error);
    return value;
}

function notice(error) {
    byId('status').textContent = errors[error.message] || 'Не удалось выполнить запрос.';
}

function setChoices(enabled) {
    choices.forEach(button => { button.disabled = !enabled; });
}

async function load() {
    const ticket = ++generation;
    const kind = byId('kind').value;
    current = undefined;
    byId('result').replaceChildren();
    byId('item').hidden = true;
    byId('analytics').hidden = true;
    byId('frame').removeAttribute('src');
    byId('reference').removeAttribute('src');
    byId('reference').hidden = true;
    byId('uia').hidden = true;
    byId('uia-rows').replaceChildren();
    setChoices(false);
    byId('status').textContent = 'Проверяем доступные наблюдения…';
    try {
        const queue = await api('queue', {kind});
        if (ticket !== generation) return;
        measures = Object.entries(queue.measures).filter(([, value]) => value === kind);
        byId('analytics').hidden = measures.length === 0;
        byId('policy').textContent = measures[0]?.[0] || '';
        byId('status').textContent = queue.items.length ? '' : 'Доступных наблюдений для разметки пока нет.';
        if (!queue.items.length) return;
        current = queue.items[0];
        byId('item').hidden = false;
        const question = comparisonQuestions[kind] ||
            'Совпадают ли кадр и данные интерфейса для этого наблюдения?';
        const decision = kind === 'same_account' && current.decision === 'match'
            ? 'Одна учётная запись' : (statuses[current.decision] || current.decision);
        byId('decision').textContent = kind === 'app_type'
            ? 'Подходит ли этому приложению тип «' + (appTypes[current.decision] || current.decision) + '»?'
            : question + ' Ответ Koan: ' + decision + '.';
        const views = current.has_reference ? ['frame', 'reference'] : ['frame'];
        const withContext = kind === 'pair_correct';
        let waiting = views.length + Number(withContext);
        const loaded = () => {
            if (ticket === generation && --waiting === 0) setChoices(true);
        };
        const query = {kind, policy_key: current.policy_key, subject: current.subject};
        views.forEach(id => {
            const frame = byId(id);
            frame.hidden = false;
            frame.onload = loaded;
            frame.onerror = () => {
                if (ticket === generation) notice(new Error('calibration_subject_gone'));
            };
            const view = id === 'reference' ? 'reference' : 'observation';
            frame.src = '/calibration/frame?' + new URLSearchParams({...query, view});
        });
        if (withContext) {
            const {rows} = await api('frame', {...query, view: 'uia'});
            if (ticket !== generation) return;
            rows.forEach(lines => {
                const row = document.createElement('li');
                row.textContent = lines.join('\n');
                byId('uia-rows').append(row);
            });
            byId('uia').hidden = false;
            loaded();
        }
    } catch (error) {
        if (ticket === generation) notice(error);
    }
}

async function save(value) {
    if (!current) return;
    const ticket = generation;
    const kind = byId('kind').value;
    const {policy_key, subject, policy_revision_seen} = current;
    setChoices(false);
    try {
        await api('label', {}, {
            method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-Koan-Calibration': 'owner-page'},
            body: JSON.stringify({kind, policy_key, subject, value, revision_seen: policy_revision_seen}),
        });
        if (ticket === generation) await load();
    } catch (error) {
        if (ticket === generation) {
            notice(error);
            if (error.message !== 'calibration_subject_gone') setChoices(true);
        }
    }
}

function percentage(value) {
    return value === null ? '—' : (value * 100).toLocaleString('ru', {maximumFractionDigits: 1}) + '%';
}

function showReport(report) {
    const summary = document.createElement('p');
    summary.textContent = 'Да: ' + report.positive + ' · Нет: ' + report.negative +
        ' · Покрытие: ' + percentage(report.coverage) + ' · Доступно: ' + report.eligible;
    const table = document.createElement('table');
    const headings = table.createTHead().insertRow();
    for (const title of ['Порог', 'Принято', 'Точность', 'Полнота']) {
        const cell = document.createElement('th');
        cell.textContent = title;
        headings.append(cell);
    }
    for (const row of report.thresholds) {
        const line = table.insertRow();
        for (const value of [row.threshold, row.predicted_positive, percentage(row.precision), percentage(row.recall)]) {
            line.insertCell().textContent = value;
        }
    }
    const inventory = document.createElement('details');
    const header = document.createElement('summary');
    header.textContent = 'Пороги до калибровки';
    const values = document.createElement('pre');
    values.textContent = JSON.stringify(report.provisional, null, 2);
    inventory.append(header, values);
    byId('result').replaceChildren(summary, table, inventory);
}

async function analyze(action) {
    if (!measures?.length) return;
    const ticket = generation;
    const [policy_key, kind] = measures[0];
    try {
        const result = await api(action, {kind, policy_key});
        if (ticket !== generation) return;
        if (action === 'report') {
            showReport(result);
        } else {
            const heading = document.createElement('p');
            heading.textContent = 'Черновик ревизии ' + result.basis.revision + ' · ' + result.receipt.id;
            const draft = document.createElement('pre');
            draft.textContent = JSON.stringify(result.policy, null, 2);
            byId('result').replaceChildren(heading, draft);
        }
    } catch (error) {
        if (ticket === generation) notice(error);
    }
}

choices.forEach(button => { button.onclick = () => save(
    button.dataset.label === 'skip' ? 'skip' : button.dataset.label === 'true'); });
byId('kind').onchange = load;
byId('report').onclick = () => analyze('report');
byId('propose').onclick = () => analyze('propose');
load();
