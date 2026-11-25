document.addEventListener('DOMContentLoaded', () => {
  window.lucide?.createIcons();
  const toggle = document.querySelector('#nav-toggle');
  toggle?.addEventListener('click', () => {
    const hidden = document.querySelector('#sidebar').classList.toggle('hidden');
    toggle.setAttribute('aria-expanded', String(!hidden));
  });
  document.querySelectorAll('[data-dismiss]').forEach(button => button.addEventListener('click', () => button.parentElement.remove()));
  document.querySelectorAll('form').forEach(form => {
    if (form.method.toLowerCase() !== 'post') return;
    form.addEventListener('submit', event => {
      if (event.defaultPrevented) return;
      if (form.dataset.submitting === 'yes') { event.preventDefault(); return; }
      form.dataset.submitting = 'yes';
      form.setAttribute('aria-busy', 'true');
    });
  });
  window.addEventListener('pageshow', () => document.querySelectorAll('form[data-submitting]').forEach(form => { delete form.dataset.submitting; form.removeAttribute('aria-busy'); }));
});
