from datetime import date, datetime

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q, Value
from django.utils import timezone


def reservation_period():
    # date + time -> timestamp without time zone; todos os horários são locais.
    return models.Func(
        models.ExpressionWrapper(F('data') + F('horario_inicio'), output_field=models.DateTimeField()),
        models.ExpressionWrapper(F('data') + F('horario_fim'), output_field=models.DateTimeField()),
        Value('[)'), function='TSRANGE', output_field=DateTimeRangeField(),
    )


def campo_inicio_ja_passou(data, horario_inicio):
    """Nome do campo culpado se o início já passou (horário local); senão None."""
    agora = timezone.localtime().replace(tzinfo=None, second=0, microsecond=0)
    if datetime.combine(data, horario_inicio) >= agora:
        return None
    return 'data' if data < agora.date() else 'horario_inicio'


INICIO_JA_PASSOU = 'O início da reserva já passou. Informe uma data e um horário futuros.'


class Reserva(models.Model):
    class Status(models.TextChoices):
        ATIVA = 'ATIVA', 'Ativa'
        CANCELADA = 'CANCELADA', 'Cancelada'
        # Solicitação do usuário comum: não ocupa a agenda até um administrador aprovar.
        PENDENTE = 'PENDENTE', 'Aguardando aprovação'
        RECUSADA = 'RECUSADA', 'Recusada'

    sala = models.ForeignKey('rooms.Sala', on_delete=models.PROTECT, related_name='reservas', verbose_name='Sala')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='reservas', verbose_name='Responsável')
    data = models.DateField('Data')
    horario_inicio = models.TimeField('Horário de início')
    horario_fim = models.TimeField('Horário de término')
    status = models.CharField('Status', max_length=9, choices=Status.choices, default=Status.ATIVA)
    criada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='reservas_registradas', verbose_name='Registrada por')
    criada_em = models.DateTimeField('Criada em', auto_now_add=True)
    atualizada_em = models.DateTimeField('Atualizada em', auto_now=True)

    class Meta:
        ordering = ['-data', 'horario_inicio', 'pk']
        verbose_name = 'Reserva'
        verbose_name_plural = 'Reservas'
        indexes = [models.Index(fields=['data', 'status'], name='reserva_data_status_idx')]
        constraints = [
            models.CheckConstraint(condition=Q(horario_fim__gt=F('horario_inicio')), name='reserva_fim_apos_inicio'),
            models.CheckConstraint(condition=Q(status__in=['ATIVA', 'CANCELADA', 'PENDENTE', 'RECUSADA']), name='reserva_status_valido'),
            ExclusionConstraint(
                name='reserva_sem_conflito_sala',
                expressions=[('sala', RangeOperators.EQUAL), (reservation_period(), RangeOperators.OVERLAPS)],
                condition=Q(status='ATIVA'),
                violation_error_message='A sala já possui uma reserva ativa neste intervalo.',
            ),
            ExclusionConstraint(
                name='reserva_sem_conflito_usuario',
                expressions=[('usuario', RangeOperators.EQUAL), (reservation_period(), RangeOperators.OVERLAPS)],
                condition=Q(status='ATIVA'),
                violation_error_message='O responsável já possui uma reserva ativa neste intervalo.',
            ),
        ]

    def __str__(self):
        return f'Reserva #{self.pk or "nova"} · {self.sala} · {self.data}'

    @property
    def badge_class(self):
        return {'ATIVA': 'text-bg-success', 'PENDENTE': 'text-bg-warning', 'RECUSADA': 'text-bg-danger'}.get(self.status, 'text-bg-secondary')

    @property
    def motivo_encerramento(self):
        """Motivo informado no cancelamento ou na recusa, se houver."""
        if self.status not in (self.Status.CANCELADA, self.Status.RECUSADA):
            return ''
        evento = self.eventos.filter(operacao__in=['CANCELAMENTO', 'RECUSA']).order_by('-momento', '-pk').first()
        return (evento.detalhes or {}).get('motivo', '') if evento else ''

    @property
    def horario_ufersa(self):
        """Notação dos blocos, como "M345"; None se o horário não segue os blocos."""
        from .horarios import notacao
        return notacao(self.horario_inicio, self.horario_fim) if self.horario_inicio and self.horario_fim else None

    def clean(self):
        super().clean()
        if self.horario_inicio and self.horario_fim and self.horario_fim <= self.horario_inicio:
            raise ValidationError({'horario_fim': 'O término deve ser estritamente posterior ao início.'})
        if self.status not in (self.Status.ATIVA, self.Status.PENDENTE):
            return
        errors = {}
        if self.sala_id and self.sala.situacao != 'DISPONIVEL':
            errors['sala'] = 'Esta sala está indisponível e não permite novas reservas.'
        elif self.sala_id and self.data:
            from rooms.models import Interdicao

            interdicao = Interdicao.vigente(self.sala_id, self.data)
            if interdicao:
                errors['sala'] = f'Esta sala está interditada {interdicao.periodo} ({interdicao.motivo}). Escolha outra sala ou outra data.'
        if self.usuario_id and not self.usuario.esta_ativo:
            errors['usuario'] = 'O responsável está inativo. Selecione uma conta ativa.'
        if errors:
            raise ValidationError(errors)
        if not all((self.data, self.horario_inicio, self.horario_fim)):
            return
        # Data válida: o início não pode já ter passado (horário local). Quem
        # registra é o administrador, sem exigência de antecedência mínima.
        campo = campo_inicio_ja_passou(self.data, self.horario_inicio)
        if campo:
            raise ValidationError({campo: INICIO_JA_PASSOU})
        conflicts = type(self).objects.filter(
            data=self.data, status=self.Status.ATIVA,
            horario_inicio__lt=self.horario_fim, horario_fim__gt=self.horario_inicio,
        ).exclude(pk=self.pk)
        room_conflict = conflicts.filter(sala_id=self.sala_id).first() if self.sala_id else None
        if room_conflict:
            errors['sala'] = f'A sala já possui reserva ativa de {room_conflict.horario_inicio:%H:%M} a {room_conflict.horario_fim:%H:%M}.'
        if self.usuario_id and conflicts.filter(usuario_id=self.usuario_id).exists():
            errors['usuario'] = 'O responsável já possui uma reserva ativa neste intervalo, inclusive em outra sala.'
        elif self.status == self.Status.PENDENTE and self.usuario_id and type(self).objects.filter(
            usuario_id=self.usuario_id, data=self.data, status=self.Status.PENDENTE,
            horario_inicio__lt=self.horario_fim, horario_fim__gt=self.horario_inicio,
        ).exclude(pk=self.pk).exists():
            errors['usuario'] = 'Você já tem uma solicitação aguardando aprovação neste intervalo.'
        if errors:
            raise ValidationError(errors)


class EventoReserva(models.Model):
    """Trilha de auditoria (RF-14, ED-05): quem fez o quê em cada reserva, e quando."""

    class Operacao(models.TextChoices):
        CRIACAO = 'CRIACAO', 'Criação'
        ALTERACAO = 'ALTERACAO', 'Alteração'
        CANCELAMENTO = 'CANCELAMENTO', 'Cancelamento'
        SOLICITACAO = 'SOLICITACAO', 'Solicitação'
        APROVACAO = 'APROVACAO', 'Aprovação'
        RECUSA = 'RECUSA', 'Recusa'

    ROTULOS = {'sala': 'Sala', 'usuario': 'Responsável', 'data': 'Data', 'horario_inicio': 'Início', 'horario_fim': 'Término', 'motivo': 'Motivo'}

    reserva = models.ForeignKey(Reserva, on_delete=models.PROTECT, related_name='eventos', verbose_name='Reserva')
    responsavel = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='eventos_de_reserva', verbose_name='Realizado por')
    operacao = models.CharField('Operação', max_length=12, choices=Operacao.choices)
    momento = models.DateTimeField('Momento', auto_now_add=True)
    # Criação: {campo: valor}. Alteração: {campo: {"de": ..., "para": ...}}. Cancelamento: {}.
    detalhes = models.JSONField('Detalhes', default=dict, blank=True)

    class Meta:
        ordering = ['momento', 'pk']
        verbose_name = 'Evento de reserva'
        verbose_name_plural = 'Eventos de reserva'
        constraints = [
            models.CheckConstraint(condition=Q(operacao__in=['CRIACAO', 'ALTERACAO', 'CANCELAMENTO', 'SOLICITACAO', 'APROVACAO', 'RECUSA']), name='evento_operacao_valida'),
        ]

    def __str__(self):
        return f'{self.get_operacao_display()} da reserva #{self.reserva_id}'

    @property
    def linhas(self):
        """Detalhes em texto para exibição, um item por campo."""
        def legivel(campo, valor):
            # Datas são gravadas em ISO (2026-12-01); na tela, dd/mm/aaaa. Vale também para registros antigos.
            if campo == 'data' and isinstance(valor, str):
                try:
                    return date.fromisoformat(valor).strftime('%d/%m/%Y')
                except ValueError:
                    pass
            return valor

        # O PostgreSQL (jsonb) não guarda a ordem das chaves; exibimos na ordem de ROTULOS.
        ordem = list(self.ROTULOS)
        itens = sorted(self.detalhes.items(), key=lambda item: ordem.index(item[0]) if item[0] in ordem else len(ordem))
        linhas = []
        for campo, valor in itens:
            rotulo = self.ROTULOS.get(campo, campo)
            if isinstance(valor, dict):
                linhas.append(f"{rotulo}: {legivel(campo, valor.get('de'))} → {legivel(campo, valor.get('para'))}")
            else:
                linhas.append(f'{rotulo}: {legivel(campo, valor)}')
        return linhas


class Notificacao(models.Model):
    """Aviso dentro do sistema sobre uma reserva (sem e-mail: LI-04).

    Some da tela quando a pessoa marca como vista, mas continua guardado
    (lida_em preenchido) para a página de histórico de notificações.
    """

    class Tipo(models.TextChoices):
        RESERVA_REGISTRADA = 'REGISTRADA', 'Reserva registrada'
        RESERVA_ALTERADA = 'ALTERADA', 'Reserva alterada'
        RESERVA_CANCELADA = 'CANCELADA', 'Reserva cancelada'
        SOLICITACAO_APROVADA = 'APROVADA', 'Solicitação aprovada'
        SOLICITACAO_RECUSADA = 'RECUSADA', 'Solicitação recusada'
        NOVA_SOLICITACAO = 'NOVA_SOLICITACAO', 'Nova solicitação'

    destinatario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notificacoes', verbose_name='Destinatário')
    reserva = models.ForeignKey(Reserva, on_delete=models.CASCADE, related_name='notificacoes', verbose_name='Reserva')
    tipo = models.CharField('Tipo', max_length=16, choices=Tipo.choices)
    mensagem = models.CharField('Mensagem', max_length=300)
    criada_em = models.DateTimeField('Criada em', auto_now_add=True)
    lida_em = models.DateTimeField('Vista em', null=True, blank=True)

    class Meta:
        ordering = ['-criada_em', '-pk']
        verbose_name = 'Notificação'
        verbose_name_plural = 'Notificações'
        indexes = [models.Index(fields=['destinatario', 'lida_em'], name='notificacao_nao_lida_idx')]

    def __str__(self):
        return f'{self.get_tipo_display()} para {self.destinatario}'

    @property
    def cor(self):
        """Cor do aviso: verde para boas notícias, vermelho para perdas, azul para o resto."""
        return {'APROVADA': 'success', 'REGISTRADA': 'success', 'RECUSADA': 'danger', 'CANCELADA': 'danger'}.get(self.tipo, 'primary')
