// Equipamento do chamado: busca no servidor (Tom Select), campos do modal conforme o tipo e a ponte com o
// modal de encerramento.
document.addEventListener('DOMContentLoaded', function () {
    var el = function (id) { return document.getElementById(id); };

    document.querySelectorAll('[data-busca-ativo]').forEach(function (select) {
        if (!window.TomSelect) return;
        var url = select.dataset.buscaAtivo;
        var requisicao;
        new TomSelect(select, {
            valueField: 'id', labelField: 'nome', searchField: [], maxItems: 1, dropdownParent: 'body',
            score: function () { return function () { return 1; }; },  // quem filtra é o servidor
            shouldLoad: function (termo) { return termo.trim().length >= 2; },
            loadThrottle: 250,
            load: function (termo, pronto) {
                var ts = this;
                if (requisicao) requisicao.abort();  // só a última digitação interessa
                requisicao = new AbortController();
                fetch(url + (url.indexOf('?') < 0 ? '?' : '&') + 'q=' + encodeURIComponent(termo), { signal: requisicao.signal })
                    .then(function (r) { return r.json(); })
                    .then(function (dados) { ts.clearOptions(); ts.buscado = termo; pronto(dados.ativos); })
                    .catch(function () { delete ts.loadedSearches[termo]; pronto(); });
            },
            render: {
                option: function (a, escape) {
                    return '<div class="hd-opcao-ativo"><strong>' + escape(a.patrimonio) + '</strong><span>' + escape(a.modelo)
                        + ' <span class="text-muted-hd">' + escape(a.tipo) + '</span></span><span class="text-muted-hd">'
                        + escape(a.local) + ' &middot; ' + escape(a.status) + '</span></div>';
                },
                no_results: function (dados) {
                    return this.buscado === dados.input ? '<div class="no-results">Nenhum equipamento encontrado</div>' : null;
                }
            },
            onChange: function (valor) { if (valor && 'enviar' in select.dataset) select.form.submit(); }
        });
    });

    var form = el('movimentarForm');
    if (form) {
        var campo = function (nome) { return form.querySelector('[data-campo="' + nome + '"]'); };
        var responsavel = form.elements.funcionario;
        var pessoas = Array.prototype.slice.call(responsavel.options);
        var ajustar = function () {
            var tipo = form.elements.tipo.value;
            var comDestino = tipo === 'transferencia' || tipo === 'emprestimo';
            campo('setor').hidden = campo('funcionario').hidden = !comDestino;
            campo('devolver_ate').hidden = tipo !== 'emprestimo';
            form.elements.devolver_ate.required = tipo === 'emprestimo';
            campo('status').hidden = tipo !== 'recolhimento';
            form.elements.setor.required = comDestino;
            // Responsável: só quem é do setor de destino.
            var atual = responsavel.value;
            responsavel.replaceChildren.apply(responsavel, pessoas.filter(function (o) {
                return !o.value || o.dataset.setor === form.elements.setor.value;
            }));
            responsavel.value = atual;
            if (responsavel.selectedIndex < 0) responsavel.value = '';
        };
        form.elements.tipo.addEventListener('change', ajustar);
        form.elements.setor.addEventListener('change', ajustar);
        ajustar();
    }

    // Encerramento: "Movimentar equipamento" leva ao modal de movimentação (ou à busca, sem equipamento
    // vinculado) e volta para cá. As anotações ficam guardadas na aba até o chamado ser encerrado.
    var encerrar = el('encerrarModal');
    if (!encerrar || !window.bootstrap) return;
    var notas = el('encerrarNotas');
    var chave = 'encerrar-' + location.pathname;
    try { notas.value = sessionStorage.getItem(chave) || ''; } catch (e) { /* sem armazenamento */ }
    notas.addEventListener('input', function () { try { sessionStorage.setItem(chave, notas.value); } catch (e) { /* idem */ } });
    notas.form.addEventListener('submit', function () { try { sessionStorage.removeItem(chave); } catch (e) { /* idem */ } });

    var ir = el('encerrarMovimentar');
    if (ir) ir.addEventListener('click', function () {
        encerrar.addEventListener('hidden.bs.modal', function () {
            if (form) {
                form.elements.encerrar.value = '1';
                bootstrap.Modal.getOrCreateInstance(el('movimentarModal')).show();
            } else if (el('vincularAtivo') && el('vincularAtivo').tomselect) {
                el('equipamento').scrollIntoView({ block: 'nearest' });
                el('vincularAtivo').tomselect.focus();
            }
        }, { once: true });
        bootstrap.Modal.getOrCreateInstance(encerrar).hide();
    });
    if (new URLSearchParams(location.search).get('encerrar')) {
        history.replaceState(null, '', location.pathname);
        bootstrap.Modal.getOrCreateInstance(encerrar).show();
    }
});
