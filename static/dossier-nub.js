document.querySelectorAll('.nub-input[data-id]').forEach(input => {
  const status = input.closest('td').querySelector('[data-nub-status]');
  let timer;

  async function save() {
    clearTimeout(timer);
    if (input.readOnly || input.value === input.defaultValue) return;
    if (!input.validity.valid) {
      status.textContent = 'Le NUB doit comporter 7 chiffres.';
      return;
    }
    const value = input.value;
    input.readOnly = true;
    status.textContent = 'Enregistrement…';
    try {
      const response = await fetch('/nub/' + input.dataset.id, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({nub: value})
      });
      if (response.status !== 204) throw new Error();
      input.defaultValue = value;
      status.textContent = 'Enregistré';
    } catch {
      status.textContent = 'Échec de l’enregistrement. Appuyez sur Entrée pour réessayer.';
    } finally {
      input.readOnly = false;
    }
  }

  input.addEventListener('input', () => {
    clearTimeout(timer);
    status.textContent = '';
    if (input.value && input.validity.valid) timer = setTimeout(save, 350);
  });
  input.addEventListener('blur', save);
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      save();
    }
  });
});
