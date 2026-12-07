# Sistema de Gerenciamento de Reserva de Salas
Aplicação web desenvolvida para centralizar o cadastro, o acompanhamento de espaços físicos e a gestão de reservas de salas da Universidade Federal Rural do Semi-Árido (UFERSA) – Campus Pau dos Ferros. O sistema oferece uma agenda visual de disponibilidade, consulta transparente de inventário e estado de conservação de equipamentos, além de bloqueio rigoroso contra conflitos de agendamento.

Disciplina: PEX0162 - Engenharia de Software

Integrantes: Alicia Samilly Oliveira Bento, Artur Santos Nogueira, Laura Beatriz Nogueira Pessoa, Marcelo Caat Amaral do Nascimento, Samuel Sarmento Ferreira

UFERSA – Departamento de Engenharias e Tecnologia (Campus Pau dos Ferros/RN)

# Sobre o Projeto

O sistema institucional anterior apresentava limitações de navegação, consultas burocráticas, falta de dados sobre equipamentos e riscos de sobreposição de horários. Para resolver essas dores, esta aplicação web divide o acesso em dois perfis principais:

Usuário Acadêmico (Aluno, Professor ou Servidor): Pode consultar salas por data, horário e bloco, visualizar a grade/calendário de ocupação, verificar a capacidade e o estado dos equipamentos de cada ambiente e acompanhar suas próprias reservas.

Administrador: Possui controle centralizado para gerenciar contas de usuários (incluindo ativação/desativação), cadastrar salas e blocos, atualizar o inventário de equipamentos e registrar, alterar ou cancelar reservas com validação transacional.

# Funcionalidades Principais

Autenticação e Controle de Acesso (RBAC): Login seguro com distinção entre perfis (Administrador e Usuário Comum) e bloqueio automático para contas inativas.

Consulta e Calendário Visual: Filtro de espaços por data, intervalo de horário e bloco, exibindo status claros (livre, ocupado ou indisponível) em grade visual.

Gestão de Espaços e Inventário: Cadastro de salas (identificação, bloco, capacidade, estado operacional) e associação de equipamentos com registro de quantidade e condição de conservação.

Prevenção de Conflitos e Concorrência: Validação no servidor que impede:Duas reservas ativas na mesma sala em horários sobrepostos ($início_A < fim_B \text{ e } início_B < fim_A$).O mesmo usuário responsável vinculado a duas reservas simultâneas, mesmo em salas diferentes.Agendamentos em salas marcadas como indisponíveis/em manutenção.

Auditoria e Histórico: Registro do administrador responsável e timestamps de criação, alteração e cancelamento de reservas.

# Tecnologias Utilizadas

De acordo com a arquitetura definida para o projeto:

Backend: Python / Django

Frontend: Django Templates + Bootstrap (Interface responsiva para desktop e dispositivos móveis)

Banco de Dados: PostgreSQL

Versionamento: Git / GitHub

# Modelo de Dados (Visão Geral)

O banco de dados relacional é estruturado nas seguintes entidades principais:

USUARIO: Armazena identificação, nome, e-mail, perfil de acesso e status (esta_ativo).

SALA: Contém nome/identificação, bloco, capacidade, status operacional e estado de conservação.

EQUIPAMENTO: Vinculado a uma sala (sala_id), registra nome/tipo, quantidade, estado de conservação e status.

RESERVA: Relaciona usuario_id e sala_id com data, horário de início/fim, status (ativa/cancelada) e metadados de auditoria.


