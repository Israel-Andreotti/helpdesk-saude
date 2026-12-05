from django.urls import path

from . import views, views_equipamento

app_name = 'chamados'

urlpatterns = [
    path('', views.ChamadoListView.as_view(), name='list'),
    path('historico/', views.ChamadoHistoricoView.as_view(), name='historico'),
    path('notificacoes/', views.ChamadoNotificacoesView.as_view(), name='notificacoes'),
    path('fila/versao/', views.ChamadoFilaVersaoView.as_view(), name='fila_versao'),
    path('fila/colunas/', views.ChamadoColunasFilaView.as_view(), name='colunas_fila'),
    path('<int:pk>/novo-usuario/novo-link/', views.ChamadoNovoLinkAtivacaoView.as_view(), name='novo_link_ativacao'),
    path('catalogo/', views.CatalogoServicosView.as_view(), name='catalogo'),
    path('catalogo/sla/<int:pk>/editar/', views.SLAEditarView.as_view(), name='sla_editar'),
    path('catalogo/categoria/cadastrar/', views.CategoriaCadastroView.as_view(), name='categoria_cadastrar'),
    path('catalogo/categoria/<int:pk>/editar/', views.CategoriaEditarView.as_view(), name='categoria_editar'),
    path('catalogo/categoria/<int:pk>/subcategorias/', views.SubcategoriaAdicionarView.as_view(), name='subcategoria_adicionar'),
    path('catalogo/subcategoria/<int:pk>/prioridade/', views.SubcategoriaPrioridadeView.as_view(), name='subcategoria_prioridade'),
    path('catalogo/subcategoria/<int:pk>/tipo/', views.SubcategoriaTipoView.as_view(), name='subcategoria_tipo'),
    path('catalogo/subcategoria/<int:pk>/emprestimo/', views.SubcategoriaEmprestimoView.as_view(), name='subcategoria_emprestimo'),
    path('catalogo/subcategoria/<int:pk>/renomear/', views.SubcategoriaRenomearView.as_view(), name='subcategoria_renomear'),
    path('catalogo/subcategoria/<int:pk>/excluir/', views.SubcategoriaExcluirView.as_view(), name='subcategoria_excluir'),
    path('novo/', views.ChamadoCreateView.as_view(), name='create'),
    path('<int:pk>/', views.ChamadoDetailView.as_view(), name='detail'),
    path('<int:pk>/pegar/', views.ChamadoPegarView.as_view(), name='pegar'),
    path('<int:pk>/procedimento/', views.ProcedimentoEntryCreateView.as_view(), name='procedimento_add'),
    path('<int:pk>/fechar/', views.ChamadoFecharView.as_view(), name='fechar'),
    path('<int:pk>/reatribuir/', views.ChamadoReatribuirView.as_view(), name='reatribuir'),
    path('<int:pk>/aguardar-solicitante/', views.ChamadoAguardarSolicitanteView.as_view(), name='aguardar_solicitante'),
    path('<int:pk>/equipamento/', views_equipamento.InformarAtivoView.as_view(), name='informar_ativo'),
    path('<int:pk>/equipamento/buscar/', views_equipamento.BuscarAtivoView.as_view(), name='buscar_ativo'),
    path('<int:pk>/equipamento/movimentar/', views_equipamento.MovimentarAtivoView.as_view(), name='movimentar_ativo'),
    path('<int:pk>/equipamento/substituir/', views_equipamento.SubstituirAtivoView.as_view(), name='substituir_ativo'),
    path(
        '<int:pk>/equipamento/cancelar/<int:movimentacao>/',
        views_equipamento.CancelarMovimentacaoView.as_view(), name='cancelar_movimentacao',
    ),
    path('<int:pk>/aguardar-fornecedor/', views.ChamadoAguardarFornecedorView.as_view(), name='aguardar_fornecedor'),
    path('<int:pk>/retomar/', views.ChamadoRetomarView.as_view(), name='retomar'),
    path('<int:pk>/responder/', views.ChamadoResponderView.as_view(), name='responder'),
    path('<int:pk>/reabrir/', views.ChamadoReabrirView.as_view(), name='reabrir'),
    path('<int:pk>/avaliar/', views.ChamadoAvaliarView.as_view(), name='avaliar'),
]
