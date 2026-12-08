import re

from django import forms
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, SetPasswordForm

from .models import Setor, Usuario


class LoginForm(AuthenticationForm):
    error_messages = {**AuthenticationForm.error_messages, 'invalid_login': 'Matrícula ou senha incorreta.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].widget.attrs.update({'class': 'form-control', 'autofocus': True, 'inputmode': 'numeric'})
        self.fields['password'].widget.attrs.update({'class': 'form-control'})


class TrocarSenhaForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['old_password'].widget.attrs.update({'class': 'form-control', 'autofocus': True})
        self.fields['new_password1'].widget.attrs.update({'class': 'form-control'})
        self.fields['new_password2'].widget.attrs.update({'class': 'form-control'})


class AtivarContaForm(SetPasswordForm):
    """Funcionário novo cria a própria senha pelo link de ativação."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['new_password1'].label = 'Crie sua senha'
        self.fields['new_password2'].label = 'Repita a senha'
        self.fields['new_password1'].widget.attrs.update({'class': 'form-control', 'autofocus': True})
        self.fields['new_password2'].widget.attrs.update({'class': 'form-control'})


class UsuarioForm(forms.ModelForm):
    """Base do cadastro e da edição de usuário."""

    class Meta:
        model = Usuario
        fields = ['first_name', 'last_name', 'email', 'telefone', 'perfil', 'setor', 'vip']
        labels = {
            'first_name': 'Nome',
            'last_name': 'Sobrenome',
            'vip': 'Solicitante VIP',
        }
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'telefone': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': '(00)00000-0000',
                'inputmode': 'numeric',
                'maxlength': '14',
                'data-telefone-mask': '',
            }),
            'perfil': forms.Select(attrs={'class': 'form-select'}),
            'setor': forms.Select(attrs={'class': 'form-select'}),
            'vip': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, editor=None, **kwargs):
        """`editor` = quem está cadastrando/editando: o campo perfil só aceita os perfis que ele pode
        conceder (validado aqui no servidor; sem editor, só solicitante — menor privilégio)."""
        super().__init__(*args, **kwargs)
        permitidos = editor.perfis_atribuiveis() if editor else [Usuario.Perfil.SOLICITANTE]
        self.fields['perfil'].choices = [(v, r) for v, r in Usuario.Perfil.choices if v in permitidos]
        if Usuario.Perfil.ADMINISTRADOR not in permitidos:
            self.fields['perfil'].help_text = 'Perfis de técnico e administrador só são concedidos por um administrador.'
        for campo in ('first_name', 'last_name', 'email'):
            if campo in self.fields:
                self.fields[campo].required = True
        self.fields['setor'].empty_label = 'Selecione um setor'

    def clean_telefone(self):
        telefone = self.cleaned_data.get('telefone', '')
        digitos = re.sub(r'\D', '', telefone)
        if not digitos:
            return ''
        if len(digitos) < 10 or len(digitos) > 11:
            raise forms.ValidationError('Telefone inválido. Informe o DDD e o número (10 ou 11 dígitos).')
        return digitos


class UsuarioCadastroForm(UsuarioForm):
    """O nome é digitado inteiro e guardado em nome e sobrenome."""

    nome_completo = forms.CharField(
        label='Nome completo', max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'off', 'autofocus': True}),
    )

    class Meta(UsuarioForm.Meta):
        fields = ['email', 'telefone', 'perfil', 'setor', 'vip']

    def clean_nome_completo(self):
        primeiro, _, resto = ' '.join(self.cleaned_data['nome_completo'].split()).partition(' ')
        if not resto:
            raise forms.ValidationError('Informe nome e sobrenome.')
        self.instance.first_name, self.instance.last_name = primeiro, resto
        return f'{primeiro} {resto}'


class UsuarioEditarForm(UsuarioForm):
    class Meta(UsuarioForm.Meta):
        fields = ['first_name', 'last_name', 'email', 'telefone', 'perfil', 'setor', 'vip']


class SetorForm(forms.ModelForm):
    class Meta:
        model = Setor
        fields = ['nome', 'critico']
        labels = {'nome': 'Nome do setor'}
        widgets = {
            'nome': forms.TextInput(attrs={'class': 'form-control', 'autofocus': True}),
            'critico': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
