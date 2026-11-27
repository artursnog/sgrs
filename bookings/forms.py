from django import forms
from django.conf import settings
from django.utils import timezone

from accounts.models import Usuario
from core.forms import BootstrapFormMixin
from rooms.models import Sala


class ReservaForm(BootstrapFormMixin, forms.Form):
    usuario = forms.ModelChoiceField(
        label='Usuário responsável', queryset=Usuario.objects.none(),
        help_text='A reserva será registrada para esta pessoa. Somente contas ativas são elegíveis.',
    )
    sala = forms.ModelChoiceField(label='Sala', queryset=Sala.objects.none())
    data = forms.DateField(label='Data', widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))
    horario_inicio = forms.TimeField(label='Início', widget=forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'))
    horario_fim = forms.TimeField(label='Término', widget=forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['usuario'].queryset = Usuario.objects.filter(esta_ativo=True).order_by('nome', 'email')
        self.fields['sala'].queryset = Sala.objects.order_by('bloco', 'nome')
        self.fields['usuario'].label_from_instance = lambda user: f'{user.nome} ({user.email})'
        self.fields['sala'].label_from_instance = lambda room: f'{room.nome} · Bloco {room.bloco} · {room.capacidade} lugares · {room.get_situacao_display()}'
        self.fields['data'].initial = timezone.localdate
        # Ajuda no navegador; a regra de verdade é validada no servidor (Reserva.clean).
        self.fields['data'].widget.attrs['min'] = timezone.localdate().isoformat()

    def clean(self):
        cleaned = super().clean()
        inicio, fim = cleaned.get('horario_inicio'), cleaned.get('horario_fim')
        if inicio and fim and fim <= inicio:
            self.add_error('horario_fim', 'O término deve ser estritamente posterior ao início.')
        return cleaned


class SolicitacaoForm(ReservaForm):
    """Pedido do usuário comum: o responsável é sempre quem está logado."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields['usuario']
        self.fields['sala'].queryset = Sala.objects.filter(situacao=Sala.Situacao.DISPONIVEL).order_by('bloco', 'nome')
        self.fields['horario_inicio'].help_text = f'Solicite com pelo menos {settings.SOLICITACAO_ANTECEDENCIA_MINIMA_HORAS} horas de antecedência.'

