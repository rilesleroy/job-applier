() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').replace(/^\s*[\u2731*]\s*/, '').replace(/\s*[\u2731*]\s*$/, '').replace(/\s*\((optional|required)\)\s*$/i, '').trim();
  const optionLabel = (e) => {
    if (e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l && clean(l.innerText)) return clean(l.innerText); }
    const l = e.closest('label'); if (l && clean(l.innerText)) return clean(l.innerText);
    const s = e.parentElement && e.parentElement.querySelector('.application-answer-alternative');
    if (s) return clean(s.innerText);
    return clean(e.value);
  };
  const container = (e) => {
    for (const s of ['.ashby-application-form-field-entry', 'li.application-question', '.application-question', '.field-wrapper', '.field']) {
      const c = e.closest(s); if (c) return c;
    }
    return e.parentElement;
  };
  const groupContainer = (e) => {
    for (const s of ['.ashby-application-form-field-entry', 'li.application-question', '.application-question', 'fieldset']) {
      const c = e.closest(s); if (c) return c;
    }
    let p = e.parentElement;
    for (let k = 0; k < 6 && p; k++) {
      if (p.querySelector('label, legend, .application-label') && p.querySelectorAll('input[type=checkbox],input[type=radio]').length > 1) return p;
      p = p.parentElement;
    }
    return e.parentElement;
  };
  const titleIn = (c) => c && c.querySelector('label.ashby-application-form-question-title, .application-label, legend');
  const labelFor = (e) => {
    const c = container(e);
    const t = titleIn(c);
    if (t && clean(t.innerText)) return { text: clean(t.innerText), el: t };
    if (e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l && clean(l.innerText)) return { text: clean(l.innerText), el: l }; }
    const wl = e.closest('label'); if (wl && clean(wl.innerText)) return { text: clean(wl.innerText), el: wl };
    if (c) { const l = c.querySelector('label'); if (l && clean(l.innerText)) return { text: clean(l.innerText), el: l }; }
    return { text: clean(e.getAttribute('aria-label') || ''), el: null };
  };
  const groupLabel = (c, inputs) => {
    const t = titleIn(c);
    if (t && clean(t.innerText)) return clean(t.innerText);
    const optLabels = new Set(inputs.map(i => (i.id && document.querySelector(`label[for="${CSS.escape(i.id)}"]`)) || i.closest('label')));
    let p = c;
    for (let k = 0; k < 4 && p; k++) {
      for (const cand of p.querySelectorAll('label, legend, .application-label')) {
        if (!optLabels.has(cand) && clean(cand.innerText)) return clean(cand.innerText);
      }
      p = p.parentElement;
    }
    return '';
  };
  const isReq = (e, labEl) => {
    if (e.required || e.getAttribute('aria-required') === 'true') return true;
    if (labEl && (/[\u2731*]/.test(labEl.innerText) || /required/i.test(labEl.className || ''))) return true;
    return false;
  };
  const skip = (e) => {
    if (e.type === 'file') return false;
    if (/requiredInput/.test(e.className || '')) return true;
    if (e.getAttribute('aria-hidden') === 'true') return true;
    const st = getComputedStyle(e);
    if ((st.display === 'none' || st.visibility === 'hidden') && e.type !== 'checkbox' && e.type !== 'radio') return true;
    return false;
  };
  const fe0 = (e) => !!e.closest('.ashby-application-form-field-entry, li.application-question, .file-upload');
  const fields = [];
  const groups = new Map();
  for (const e of document.querySelectorAll('input, textarea, select')) {
    const type = e.tagName === 'TEXTAREA' ? 'textarea' : e.tagName === 'SELECT' ? 'select' : (e.type || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type)) continue;
    if (e.name === 'g-recaptcha-response' || /recaptcha|captcha/i.test(e.id)) continue;
    if (skip(e)) continue;
    if (type === 'checkbox' || type === 'radio') {
      if (e.closest('.ashby-application-form-input-yesno')) continue; // handled below
      const c = groupContainer(e);
      if (!groups.has(c)) groups.set(c, []);
      groups.get(c).push(e);
      continue;
    }
    const lab = labelFor(e);
    let label = lab.text;
    let kind = type;
    if (e.getAttribute('role') === 'combobox' || /select__input/.test(e.className || '')) kind = 'combobox';
    if (type === 'file') {
      if (e.closest('[class*=autofill]')) continue; // "Autofill from resume" dropzone, not the resume field
      const c = container(e);
      const t = (c ? c.innerText : '') + ' ' + e.id + ' ' + e.name;
      if (/cover/i.test(t)) label = 'Cover Letter';
      else if (/resume|\bcv\b/i.test(t)) label = 'Resume/CV';
      else if (!fe0(e)) continue; // autofill dropzone outside a field entry
    }
    if (type === 'tel' && (!label || /\d/.test(label))) label = 'Phone';
    if (!label && e.placeholder && !/type here|start typing|select/i.test(e.placeholder)) label = clean(e.placeholder);
    if (!label && kind !== 'file') continue;
    const c = container(e);
    const d = c && c.querySelector('.ashby-application-form-question-description, .description');
    const f = { label, kind, type, id: e.id || '', name: e.name || '', required: isReq(e, lab.el),
                options: [], description: d ? clean(d.innerText) : '' };
    if (type === 'select') f.options = [...e.options].map(o => clean(o.text)).filter(t => t && !/^select/i.test(t));
    fields.push(f);
  }
  for (const [c, inputs] of groups.entries()) {
    const types = new Set(inputs.map(i => i.type));
    let kind = types.has('radio') && !types.has('checkbox') ? 'radio' : (inputs.length === 1 ? 'checkbox' : 'checkbox_group');
    let label = kind === 'checkbox' ? labelFor(inputs[0]).text : groupLabel(c, inputs);
    const t = titleIn(c);
    if (t && clean(t.innerText)) label = clean(t.innerText);
    if (!label) continue;
    let options = inputs.map(optionLabel);
    if (kind === 'checkbox' && options.length === 1 && /consent|agree|acknowledge/i.test(label + options[0]) === false && options[0] === 'on') options = ['Yes', 'No'];
    fields.push({ label, kind, type: kind, id: '', name: inputs[0].name || '',
      required: inputs.some(i => i.required || i.getAttribute('aria-required') === 'true') || (t ? isReq(inputs[0], t) : false),
      options, description: '' });
  }
  for (const fe of document.querySelectorAll('.ashby-application-form-field-entry')) {
    const yn = fe.querySelector('.ashby-application-form-input-yesno');
    if (!yn) continue;
    const t = fe.querySelector('label.ashby-application-form-question-title');
    const d = fe.querySelector('.ashby-application-form-question-description');
    fields.push({ label: t ? clean(t.innerText) : '', kind: 'yesno', type: 'yesno', id: '',
      name: fe.getAttribute('data-field-path') || '', required: t ? /required/i.test(t.className) : false,
      options: [...yn.querySelectorAll('button')].map(b => clean(b.innerText)).filter(Boolean),
      description: d ? clean(d.innerText) : '' });
  }
  return fields;
}
