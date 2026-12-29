"""Erros do mcp-kicad.

Códigos no formato MK-<área>-<n> para que a mensagem devolvida ao agente diga
onde olhar sem precisar de stack trace.
"""


class McpKicadError(Exception):
    """Base. Todo erro exposto ao cliente MCP herda daqui."""

    code = "MK-GEN-000"

    def __str__(self) -> str:
        return f"[{self.code}] {super().__str__()}"


class KicadCliNotFound(McpKicadError):
    code = "MK-CLI-001"


class KicadCliFailed(McpKicadError):
    code = "MK-CLI-002"

    def __init__(self, message: str, *, returncode: int, stderr: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class IpcUnavailable(McpKicadError):
    """Sessão do KiCad não encontrada, ou recurso que a versão não suporta."""

    code = "MK-IPC-001"


class UnsupportedByVersion(McpKicadError):
    """A operação existe na biblioteca mas não na versão do KiCad instalada."""

    code = "MK-IPC-002"


class ProfileNotFound(McpKicadError):
    code = "MK-FAB-001"


class RotationTableUnavailable(McpKicadError):
    """Tabela de correção de rotação (CPL) ausente do cache, ou download falhou."""

    code = "MK-FAB-002"


class RotationTableInvalid(McpKicadError):
    """Cache da tabela de correção de rotação existe mas está malformado/ilegível."""

    code = "MK-FAB-003"


class UnexpectedCliOutput(McpKicadError):
    """Saída do kicad-cli não tem a coluna/formato que o parsing espera.

    Levantado em vez de deixar KeyError/ValueError cru vazar do csv.DictReader
    para o cliente MCP — sinal de que uma versão futura do kicad-cli mudou
    nome de coluna ou formato de valor.
    """

    code = "MK-FAB-004"


class InvalidPath(McpKicadError):
    code = "MK-GEN-002"


class InternalError(McpKicadError):
    """Exceção inesperada (falha de E/S, bug) convertida em erro de tool pelo `_guard`.

    A mensagem carrega o tipo e o texto da exceção original, que sem isso o SDK
    esconderia do agente (mcp>=2.3 devolve só "Error executing tool X").
    """

    code = "MK-INT-001"


class ValidateGraphInvalid(McpKicadError):
    """Grafo de checks ou configuração do `validate` inválidos.

    Cobre ciclo, id duplicado/desconhecido, estágio inválido, JSON de override
    ilegível e flags inválidas (perfil, gate, until/only/skip).
    """

    code = "MK-VAL-001"


class SnapshotMutated(McpKicadError):
    """Snapshot do `validate` alterado por um check ou inválido (link para fora do projeto)."""

    code = "MK-VAL-002"


class PluginOutputInvalid(McpKicadError):
    """Plugin de revisão (S5) falhou ou não devolveu um bloco JSON válido."""

    code = "MK-VAL-003"


class OutputOutsideProject(McpKicadError):
    """Saída do `validate` fora do diretório do projeto (ou via link simbólico plantado)."""

    code = "MK-VAL-004"


class ExternalToolNotFound(McpKicadError):
    """Programa externo opcional (KiTherm, padne, boardkit) ausente ou inexecutável."""

    code = "MK-EXT-001"


class ExternalToolFailed(McpKicadError):
    """Programa externo falhou, estourou o tempo ou devolveu saída fora do formato."""

    code = "MK-EXT-002"


class InvalidPowerFile(McpKicadError):
    """Arquivo de potências da simulação térmica malformado."""

    code = "MK-EXT-003"


class CodeExecutionNotAllowed(McpKicadError):
    """A operação executaria código Python do usuário sem consentimento explícito."""

    code = "MK-EXT-004"
