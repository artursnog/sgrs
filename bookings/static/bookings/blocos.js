// Tabela de blocos: mostra só o turno escolhido e marca os blocos já ocupados.
// Sem JavaScript, todos os turnos aparecem e o servidor valida tudo do mesmo jeito.
(function () {
  const script = document.currentScript;
  const tabela = document.querySelector('[data-blocos]');
  const turno = document.getElementById('id_turno');
  const sala = document.getElementById('id_sala');
  const data = document.getElementById('id_data');
  if (!tabela || !turno) return;

  const aviso = document.createElement('p');
  aviso.className = 'text-secondary small mb-0';
  aviso.textContent = 'Selecione o turno para ver os horários.';
  tabela.prepend(aviso);
  let avisoSala = '';  // motivo da interdição, que não some ao trocar de turno

  function mostrarTurno(limpar) {
    tabela.querySelectorAll('[data-turno]').forEach(function (grupo) {
      const ativo = grupo.dataset.turno === turno.value;
      grupo.hidden = !ativo;
      if (!ativo && limpar) grupo.querySelectorAll('input').forEach(function (caixa) { caixa.checked = false; });
    });
    aviso.hidden = !!turno.value && !avisoSala;
  }

  let pedido = 0;
  function marcarOcupados() {
    const valorData = data ? data.value.trim() : '';
    const pronto = sala && sala.value && /^\d{2}\/\d{2}\/\d{4}$|^\d{8}$|^\d{4}-\d{2}-\d{2}$/.test(valorData);
    const params = new URLSearchParams({ sala: pronto ? sala.value : '', data: valorData });
    if (script.dataset.exceto) params.set('exceto', script.dataset.exceto);
    const atual = ++pedido;
    const aplicar = function (resposta) {
      if (atual !== pedido) return;  // resposta antiga chegou depois de uma nova escolha
      const ocupados = new Set(resposta.ocupados || []);
      const rotuloOcupado = resposta.sala_indisponivel ? 'Indisponível' : 'Ocupado';
      avisoSala = resposta.aviso || '';
      aviso.hidden = !!turno.value && !avisoSala;
      aviso.textContent = resposta.aviso || 'Selecione o turno para ver os horários.';
      aviso.className = resposta.aviso ? 'alert alert-warning small py-2 mb-2' : 'text-secondary small mb-0';
      tabela.querySelectorAll('[data-bloco]').forEach(function (rotulo) {
        const caixa = document.getElementById(rotulo.htmlFor);
        const ocupado = ocupados.has(rotulo.dataset.bloco);
        rotulo.classList.toggle('bloco-ocupado', ocupado);
        rotulo.querySelector('.bloco-status').textContent = ocupado ? rotuloOcupado : '';
        caixa.disabled = ocupado && !caixa.checked;  // um bloco já marcado continua desmarcável
      });
    };
    if (!pronto) { aplicar({}); return; }
    fetch(script.dataset.url + '?' + params, { headers: { Accept: 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : {}; })
      .then(aplicar)
      .catch(function () { aplicar({}); });
  }

  turno.addEventListener('change', function () { mostrarTurno(true); });
  if (sala) sala.addEventListener('change', marcarOcupados);
  if (data) data.addEventListener('input', marcarOcupados);
  mostrarTurno(false);
  marcarOcupados();
})();
