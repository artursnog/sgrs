from django import forms
from django.conf import settings
from django.utils import timezone

from accounts.models import Usuario
from core.forms import BootstrapFormMixin, DataField
from rooms.models import Sala

from . import horarios
from .models import INICIO_JA_PASSOU, campo_inicio_ja_passou


class BlocosWidget(forms.CheckboxSelectMultiple):
    """Tabela de blocos agrupada por turno; o JavaScript da página marca os ocupados."""

    template_name = 'bookings/widgets/blocos.html'
    # Não é uma caixinha única: form_fields.html deve pôr o rótulo antes, como num campo comum.
    input_type = 'blocos'

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        escolhidos = set(value or [])
        context['widget']['turnos'] = [
            {'codigo': turno, 'nome': nome, 'blocos': [
                {'bloco': bloco, 'id': f"{context['widget']['attrs'].get('id', 'id_' + name)}_{bloco.codigo}", 'marcado': bloco.codigo in escolhidos}
                for bloco in horarios.BLOCOS if bloco.turno == turno
            ]}
            for turno, nome in horarios.TURNOS
        ]
        return context


class ReservaForm(BootstrapFormMixin, forms.Form):
    usuario = forms.ModelChoiceField(
        label='Usuário responsável', queryset=Usuario.objects.none(),
        help_text='A reserva será registrada para esta pessoa. Somente contas ativas são elegíveis.',
    )
    sala = forms.ModelChoiceField(label='Sala', queryset=Sala.objects.none())
    data = DataField(label='Data')
    turno = forms.ChoiceField(label='Turno', choices=[('', 'Selecione o turno')] + horarios.TURNOS)
    blocos = forms.MultipleChoiceField(
        label='Horários', widget=BlocosWidget,
        choices=[(bloco.codigo, bloco.rotulo) for bloco in horarios.BLOCOS],
        help_text='Marque os blocos seguidos que a reserva vai ocupar.',
        error_messages={'required': 'Selecione ao menos um bloco de horário.'},
    )
    # Só na criação pelo administrador; a edição e a solicitação removem estes campos.
    repetir_semanalmente = forms.BooleanField(label='Repetir toda semana', required=False)
    data_fim_repeticao = DataField(
        label='Repetir até', required=False,
        help_text='Último dia em que a reserva pode se repetir, no mesmo dia da semana e nos mesmos blocos.',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['usuario'].queryset = Usuario.objects.filter(esta_ativo=True).order_by('nome', 'email')
        self.fields['sala'].queryset = Sala.objects.order_by('bloco', 'nome')
        self.fields['usuario'].label_from_instance = lambda user: f'{user.nome} ({user.email})'
        self.fields['sala'].label_from_instance = lambda room: f'{room.nome} · Bloco {room.bloco} · {room.capacidade} lugares · {room.get_situacao_display()}'
        self.fields['data'].initial = timezone.localdate
        # Só ajuda o calendário a apagar dias passados; quem decide é o servidor (Reserva.clean).
        self.fields['data'].widget.attrs['data-min'] = timezone.localdate().isoformat()
        self.fields['data_fim_repeticao'].widget.attrs['data-min'] = timezone.localdate().isoformat()

    @staticmethod
    def initial_do_intervalo(inicio, fim):
        """Pré-seleção de turno e blocos para um intervalo já existente (edição ou link)."""
        codigos = horarios.blocos_do_intervalo(inicio, fim)
        return {'turno': codigos[0][0], 'blocos': codigos} if codigos else {}

    def clean(self):
        cleaned = super().clean()
        codigos, turno, data = cleaned.get('blocos'), cleaned.get('turno'), cleaned.get('data')
        if not codigos:
            return cleaned
        if turno and any(codigo[0] != turno for codigo in codigos):
            self.add_error('blocos', 'Os blocos marcados não pertencem ao turno escolhido.')
            return cleaned
        try:
            inicio, fim = horarios.intervalo_dos_blocos(codigos)
        except ValueError as error:
            self.add_error('blocos', str(error))
            return cleaned
        cleaned['horario_inicio'], cleaned['horario_fim'] = inicio, fim
        # Já no formulário, para o erro aparecer junto dos demais em vez de esperar o salvamento.
        campo = campo_inicio_ja_passou(data, inicio) if data else None
        if campo:
            self.add_error('data' if campo == 'data' else 'blocos', INICIO_JA_PASSOU)
        return cleaned

    def clean_data_fim_repeticao(self):
        fim = self.cleaned_data.get('data_fim_repeticao')
        if not self.cleaned_data.get('repetir_semanalmente'):
            return None  # caixa desmarcada: a data é ignorada
        data = self.cleaned_data.get('data')
        if fim is None:
            raise forms.ValidationError('Informe até quando a reserva deve se repetir.')
        if data and fim <= data:
            raise forms.ValidationError('A repetição precisa terminar depois da data da reserva.')
        semanas = settings.RESERVA_REPETICAO_MAXIMA_SEMANAS
        if data and (fim - data).days // 7 + 1 > semanas:
            raise forms.ValidationError(f'A repetição pode ter no máximo {semanas} semanas (cerca de um semestre).')
        return fim

    def dados_reserva(self):
        """Campos que os serviços de reserva recebem (o turno e os blocos viram início e término)."""
        campos = ('usuario', 'sala', 'data', 'horario_inicio', 'horario_fim', 'repetir_semanalmente', 'data_fim_repeticao')
        return {campo: self.cleaned_data[campo] for campo in campos if campo in self.cleaned_data}


class SolicitacaoForm(ReservaForm):
    """Pedido do usuário comum: o responsável é sempre quem está logado."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields['usuario']
        # Repetição é decisão da administração; o pedido é sempre de uma data.
        del self.fields['repetir_semanalmente']
        del self.fields['data_fim_repeticao']
        self.fields['sala'].queryset = Sala.objects.filter(situacao=Sala.Situacao.DISPONIVEL).order_by('bloco', 'nome')
        self.fields['blocos'].help_text = (
            f'Marque os blocos seguidos que a reserva vai ocupar. Solicite com pelo menos '
            f'{settings.SOLICITACAO_ANTECEDENCIA_MINIMA_HORAS} horas de antecedência.'
        )


class ConfirmaEncerramentoMixin:
    """Pede confirmação antes de salvar uma mudança que cancela reservas de outras pessoas.

    Na primeira tentativa, o formulário volta com a lista das reservas afetadas
    (form.afetadas), uma caixa "Confirmo" e, se pede_motivo, um campo de motivo.
    Só a segunda tentativa, com a caixa marcada, passa na validação.
    A subclasse define reservas_afetadas(cleaned) -> queryset ou None.
    """

    pede_motivo = True
    afetadas = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Escondidos até serem necessários; o template não mostra campos ocultos.
        # Ordem na tela: lista das reservas, motivo e, por último, a caixa de confirmação.
        self.fields['motivo_encerramento'] = forms.CharField(required=False, max_length=200, widget=forms.HiddenInput)
        self.fields['confirmar_encerramento'] = forms.BooleanField(required=False, widget=forms.HiddenInput)

    def reservas_afetadas(self, cleaned):
        raise NotImplementedError

    def _rotular(self, nome, label, help_text=''):
        # O Django cria os BoundFields (que guardam label e help_text) antes do clean();
        # mudar só o Field não alteraria o que aparece na tela.
        for alvo in (self.fields[nome], self[nome]):
            alvo.label, alvo.help_text = label, help_text

    def _exigir_confirmacao(self, cleaned):
        afetadas = self.reservas_afetadas(cleaned)
        self.afetadas = list(afetadas) if afetadas is not None else []
        if not self.afetadas:
            return
        total = len(self.afetadas)
        if self.pede_motivo:
            campo = self.fields['motivo_encerramento']
            campo.widget = forms.TextInput(attrs={'class': 'form-control', 'maxlength': '200'})
            self._rotular('motivo_encerramento', 'Motivo (enviado aos responsáveis)',
                          'Ex.: reforma do telhado. Quem teve a reserva cancelada recebe este texto na notificação.')
            if not (cleaned.get('motivo_encerramento') or '').strip():
                self.add_error('motivo_encerramento', 'Informe o motivo: os responsáveis precisam saber por que a reserva foi cancelada.')
        caixa = self.fields['confirmar_encerramento']
        caixa.widget = forms.CheckboxInput(attrs={'class': 'form-check-input'})
        self._rotular('confirmar_encerramento', f'Confirmo o cancelamento das {total} reserva(s) e pedido(s) listados acima.')
        if not cleaned.get('confirmar_encerramento'):
            self.add_error('confirmar_encerramento', 'Confira a lista e marque a confirmação para salvar.')

    def clean(self):
        cleaned = super().clean()
        if not self.errors:  # só pergunta quando o resto do formulário já está correto
            self._exigir_confirmacao(cleaned)
        return cleaned
