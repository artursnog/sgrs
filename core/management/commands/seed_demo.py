"""Cria salas e inventário de demonstração, sem senhas ou contas predefinidas."""
from django.core.management.base import BaseCommand
from django.db import transaction
from rooms.models import Equipamento, Sala


class Command(BaseCommand):
    help = 'Cria três salas de demonstração e equipamentos, sem alterar registros existentes.'

    @transaction.atomic
    def handle(self, *args, **options):
        items = [
            ('Sala de aula 01', 'A', 40, Sala.Situacao.DISPONIVEL, 'Espaço para aulas e encontros acadêmicos.', 'Projetor', Equipamento.Estado.BOM),
            ('Laboratório de informática', 'B', 25, Sala.Situacao.DISPONIVEL, 'Laboratório com estações de trabalho.', 'Computador', Equipamento.Estado.REGULAR),
            ('Sala de reuniões', 'A', 12, Sala.Situacao.INDISPONIVEL, 'Temporariamente em manutenção.', 'Ar-condicionado', Equipamento.Estado.DEFEITUOSO),
        ]
        for nome, bloco, capacidade, situacao, descricao, equipamento, estado in items:
            sala, _ = Sala.objects.get_or_create(nome=nome, bloco=bloco, defaults={
                'capacidade': capacidade, 'situacao': situacao, 'descricao': descricao,
            })
            Equipamento.objects.get_or_create(sala=sala, nome=equipamento, defaults={
                'quantidade': 25 if equipamento == 'Computador' else 1, 'estado_conservacao': estado,
            })
        self.stdout.write(self.style.SUCCESS('Salas de demonstração preparadas. Nenhuma conta foi criada.'))
