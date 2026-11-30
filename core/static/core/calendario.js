// Calendário dos campos de data (input[data-calendario]) usando o flatpickr.
// Mostra e grava dd/mm/aaaa, aceita digitação e, com data-min="aaaa-mm-dd",
// apaga os dias anteriores. A regra de verdade continua no servidor.
(function () {
  if (!window.flatpickr) return;  // sem a biblioteca, o campo de texto continua funcionando

  function lerIso(texto) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(texto || '');
    return m ? new Date(+m[1], +m[2] - 1, +m[3]) : undefined;
  }

  document.querySelectorAll('input[data-calendario]').forEach(function (campo) {
    window.flatpickr(campo, {
      locale: 'pt',
      dateFormat: 'd/m/Y',
      allowInput: true,        // continua dando para digitar 01/12/2026
      disableMobile: true,     // o seletor nativo do celular voltaria a mostrar mês/dia/ano
      minDate: lerIso(campo.dataset.min),
      // O flatpickr dispara "input" e "change" ao escolher o dia: a tabela de blocos se atualiza sozinha.
    });
  });
})();
