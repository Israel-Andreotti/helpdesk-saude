from django.urls import path

from . import views

app_name = 'ativos'

urlpatterns = [
    path('', views.AtivoListView.as_view(), name='list'),
    path('cadastrar/', views.AtivoCadastroView.as_view(), name='cadastrar'),
    path('importar/', views.AtivoImportarView.as_view(), name='importar'),
    path('importar/modelo.csv', views.AtivoImportarModeloView.as_view(), name='importar_modelo'),
    path('emprestimos/', views.EmprestimoListView.as_view(), name='emprestimos'),
    path('emprestimos/<int:pk>/devolver/', views.EmprestimoDevolverView.as_view(), name='emprestimo_devolver'),
    path('emprestimos/<int:pk>/prorrogar/', views.EmprestimoProrrogarView.as_view(), name='emprestimo_prorrogar'),
    path('<int:pk>/editar/', views.AtivoEditarView.as_view(), name='editar'),
    path('<int:pk>/historico/', views.AtivoHistoricoView.as_view(), name='historico'),
    path('<int:pk>/excluir/', views.AtivoExcluirView.as_view(), name='excluir'),
]
