"""Backend de On-Screen Display (OSD) via memória compartilhada do RTSS (Win32 ctypes)."""

from __future__ import annotations

import atexit
import ctypes
import logging
import struct
import threading
import time
import weakref
from collections.abc import Callable
from ctypes import wintypes
from typing import Any, Protocol

from core.models import BackendHealth, BackendStatus

logger = logging.getLogger(__name__)

RTSS_MAPPING_NAME = "RTSSSharedMemoryV2"
FILE_MAP_ALL_ACCESS = 0x000F001F

# TODO: Validar constante dwSignature ('RTSS' = 0x52545353 como multi-char literal C no MSVC
# little-endian, cujos bytes em memória são b"SSTR", vs bytes b"RTSS" = 0x53535452) contra o
# arquivo oficial RTSSSharedMemory.h da instalação do RTSS do usuário.
RTSS_SIGNATURE_V2 = (ord("R") << 24) | (ord("T") << 16) | (ord("S") << 8) | ord("S")  # 0x52545353
RTSS_SIGNATURE_DEAD = (ord("D") << 24) | (ord("E") << 16) | (ord("A") << 8) | ord("D")  # 0x44414544

RTSS_MIN_VERSION = 0x00020000  # v2.0+
RTSS_EXTENDED_OSD_MIN_VERSION = 0x00020007  # v2.7+ (introduz szOSDEx de 4096 bytes)

# TODO: Validar layout exato de RTSS_SHARED_MEMORY e RTSS_SHARED_MEMORY_OSD_ENTRY contra o
# arquivo oficial RTSSSharedMemory.h da instalação do RTSS do usuário.
OSD_TEXT_OFFSET = 0
OSD_TEXT_SIZE = 256
OSD_OWNER_OFFSET = 256
OSD_OWNER_SIZE = 256
OSD_MIN_ENTRY_SIZE = OSD_TEXT_SIZE + OSD_OWNER_SIZE  # 512 bytes

OSD_EX_TEXT_OFFSET = 512
OSD_EX_TEXT_SIZE = 4096
OSD_EX_MIN_ENTRY_SIZE = OSD_MIN_ENTRY_SIZE + OSD_EX_TEXT_SIZE  # 4608 bytes

MAX_REASONABLE_OSD_SLOTS = 256
MAX_REASONABLE_ENTRY_SIZE = 1024 * 1024  # 1 MiB por slot (proteção contra corrupção)

DEFAULT_OSD_OWNER = "HwPanel"
DEFAULT_ENCODING = "cp1252"
BACKOFF_SCHEDULE: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0)

MutableBuffer = bytearray | memoryview


# TODO: Validar layout exato de RTSS_SHARED_MEMORY e RTSS_SHARED_MEMORY_OSD_ENTRY contra o
# arquivo oficial RTSSSharedMemory.h da instalação do RTSS do usuário.
class RtssSharedMemoryHeader(ctypes.LittleEndianStructure):
    """Cabeçalho principal auto-descritivo da seção RTSSSharedMemoryV2."""

    _pack_ = 1
    _fields_ = [
        ("dwSignature", ctypes.c_uint32),
        ("dwVersion", ctypes.c_uint32),
        ("dwAppEntrySize", ctypes.c_uint32),
        ("dwAppArrOffset", ctypes.c_uint32),
        ("dwAppArrSize", ctypes.c_uint32),
        ("dwOSDEntrySize", ctypes.c_uint32),
        ("dwOSDArrOffset", ctypes.c_uint32),
        ("dwOSDArrSize", ctypes.c_uint32),
        ("dwOSDFrame", ctypes.c_uint32),
    ]


HEADER_SIZE = ctypes.sizeof(RtssSharedMemoryHeader)
OSD_FRAME_OFFSET = RtssSharedMemoryHeader.dwOSDFrame.offset


class RtssError(Exception):
    """Erro base do backend OSD do RTSS."""


class RtssDisconnectedError(RtssError):
    """Memória compartilhada do RTSS indisponível ou em encerramento ('DEAD')."""


class RtssInvalidHeaderError(RtssError):
    """Cabeçalho RTSSSharedMemoryV2 inválido, corrompido ou incompatível."""


class RtssNoFreeSlotError(RtssError):
    """Nenhum slot OSD disponível nos índices 1..dwOSDArrSize-1."""


class SharedMemoryMapping(Protocol):
    """Protocolo para view mapeada da memória compartilhada (Win32 real ou mock)."""

    @property
    def buffer(self) -> MutableBuffer: ...

    def close(self) -> None: ...


# ---------------------------------------------------------------------------
# Funções puras de parsing, validação e serialização sobre buffer mutável
# ---------------------------------------------------------------------------


def parse_header(buf: bytearray | memoryview | bytes) -> RtssSharedMemoryHeader:
    """Lê e valida os campos estruturais do cabeçalho RTSSSharedMemoryV2."""
    if len(buf) < HEADER_SIZE:
        raise RtssInvalidHeaderError(
            f"Buffer menor que o cabeçalho RTSS ({len(buf)} < {HEADER_SIZE} bytes)."
        )

    header = RtssSharedMemoryHeader.from_buffer_copy(bytes(buf[:HEADER_SIZE]))

    if header.dwSignature == RTSS_SIGNATURE_DEAD:
        raise RtssDisconnectedError("Memória compartilhada do RTSS marcada como DEAD.")

    if header.dwSignature != RTSS_SIGNATURE_V2:
        raise RtssInvalidHeaderError(
            f"Assinatura RTSS inválida: 0x{header.dwSignature:08X} "
            f"(esperado 0x{RTSS_SIGNATURE_V2:08X})."
        )

    if header.dwVersion < RTSS_MIN_VERSION:
        raise RtssInvalidHeaderError(
            f"Versão RTSS não suportada: 0x{header.dwVersion:08X} "
            f"(mínimo 0x{RTSS_MIN_VERSION:08X})."
        )

    if (
        header.dwOSDEntrySize < OSD_MIN_ENTRY_SIZE
        or header.dwOSDEntrySize > MAX_REASONABLE_ENTRY_SIZE
    ):
        raise RtssInvalidHeaderError(
            f"dwOSDEntrySize inválido ou incompatível: {header.dwOSDEntrySize} bytes."
        )

    if header.dwOSDArrOffset < HEADER_SIZE:
        raise RtssInvalidHeaderError(
            f"dwOSDArrOffset inválido ({header.dwOSDArrOffset} < {HEADER_SIZE})."
        )

    if header.dwOSDArrSize > MAX_REASONABLE_OSD_SLOTS:
        raise RtssInvalidHeaderError(
            f"dwOSDArrSize excede limite de segurança ({header.dwOSDArrSize})."
        )

    return header


def compute_required_buffer_size(header: RtssSharedMemoryHeader) -> int:
    """Calcula o tamanho mínimo em bytes necessário para acessar todo o array de OSD."""
    osd_end = int(header.dwOSDArrOffset) + int(header.dwOSDArrSize) * int(header.dwOSDEntrySize)
    return max(HEADER_SIZE, osd_end)


def validate_buffer_bounds(
    buf: bytearray | memoryview | bytes,
    header: RtssSharedMemoryHeader,
) -> None:
    """Garante que o buffer comporta todos os slots descritos pelo cabeçalho."""
    required = compute_required_buffer_size(header)
    if len(buf) < required:
        raise RtssInvalidHeaderError(
            f"Buffer truncado para o array de OSD ({len(buf)} < {required} bytes)."
        )


def supports_extended_osd(header: RtssSharedMemoryHeader) -> bool:
    """Indica se o cabeçalho suporta o campo estendido szOSDEx (4096 bytes, v2.7+)."""
    return bool(
        header.dwVersion >= RTSS_EXTENDED_OSD_MIN_VERSION
        and header.dwOSDEntrySize >= OSD_EX_MIN_ENTRY_SIZE
    )


def calculate_slot_offset(header: RtssSharedMemoryHeader, slot_index: int) -> int:
    """Calcula dinamicamente o offset em bytes de um slot OSD a partir do cabeçalho."""
    num_slots = int(header.dwOSDArrSize)
    if slot_index < 0 or slot_index >= num_slots:
        raise IndexError(f"Índice de slot OSD fora do intervalo: {slot_index} (total={num_slots}).")
    return int(header.dwOSDArrOffset) + slot_index * int(header.dwOSDEntrySize)


def encode_c_string_field(
    text: str,
    field_size: int,
    encoding: str = DEFAULT_ENCODING,
) -> bytes:
    """Codifica string C truncada com reserva obrigatória de '\\x00' e limpeza residual."""
    if field_size < 1:
        raise ValueError("field_size deve ser >= 1 para comportar o terminador nulo.")
    encoded = text.encode(encoding, errors="replace")
    max_useful = field_size - 1
    payload = encoded[:max_useful]
    zero_pad = field_size - len(payload)
    return payload + (b"\x00" * zero_pad)


def read_c_string_field(
    buf: bytearray | memoryview | bytes,
    offset: int,
    field_size: int,
    encoding: str = DEFAULT_ENCODING,
) -> str:
    """Lê string C terminada em '\\x00' a partir de uma fatia de tamanho fixo."""
    raw = bytes(buf[offset : offset + field_size])
    nul_idx = raw.find(0)
    if nul_idx != -1:
        raw = raw[:nul_idx]
    return raw.decode(encoding, errors="replace")


def read_slot_owner(
    buf: bytearray | memoryview | bytes,
    header: RtssSharedMemoryHeader,
    slot_index: int,
    encoding: str = DEFAULT_ENCODING,
) -> str:
    """Retorna o identificador szOSDOwner do slot informado."""
    slot_offset = calculate_slot_offset(header, slot_index)
    return read_c_string_field(
        buf,
        slot_offset + OSD_OWNER_OFFSET,
        OSD_OWNER_SIZE,
        encoding=encoding,
    )


def read_slot_text(
    buf: bytearray | memoryview | bytes,
    header: RtssSharedMemoryHeader,
    slot_index: int,
    *,
    extended: bool = False,
    encoding: str = DEFAULT_ENCODING,
) -> str:
    """Lê o texto gravado em szOSD (ou szOSDEx quando extended=True) de um slot."""
    slot_offset = calculate_slot_offset(header, slot_index)
    if extended:
        if not supports_extended_osd(header):
            raise RtssInvalidHeaderError("Cabeçalho não suporta szOSDEx.")
        return read_c_string_field(
            buf,
            slot_offset + OSD_EX_TEXT_OFFSET,
            OSD_EX_TEXT_SIZE,
            encoding=encoding,
        )
    return read_c_string_field(
        buf,
        slot_offset + OSD_TEXT_OFFSET,
        OSD_TEXT_SIZE,
        encoding=encoding,
    )


def _validate_owner_name(owner: str, encoding: str = DEFAULT_ENCODING) -> None:
    """Garante que o nome do owner não é vazio nem excede 255 bytes."""
    raw = owner.encode(encoding, errors="replace")
    if not raw:
        raise ValueError("O identificador szOSDOwner não pode ser vazio.")
    if len(raw) >= OSD_OWNER_SIZE:
        raise ValueError(
            f"O identificador szOSDOwner excede {OSD_OWNER_SIZE - 1} bytes ({len(raw)})."
        )


def find_osd_slot(
    buf: bytearray | memoryview | bytes,
    header: RtssSharedMemoryHeader,
    owner: str = DEFAULT_OSD_OWNER,
    encoding: str = DEFAULT_ENCODING,
) -> int:
    """Localiza slot existente do owner ou primeiro slot livre a partir do índice 1.

    O slot 0 jamais é alocado como slot livre para preservar compatibilidade com o
    MSI Afterburner.
    """
    _validate_owner_name(owner, encoding=encoding)
    validate_buffer_bounds(buf, header)
    num_slots = int(header.dwOSDArrSize)

    for slot_idx in range(num_slots):
        if read_slot_owner(buf, header, slot_idx, encoding=encoding) == owner:
            return slot_idx

    for slot_idx in range(1, num_slots):
        if read_slot_owner(buf, header, slot_idx, encoding=encoding) == "":
            return slot_idx

    raise RtssNoFreeSlotError(
        f"Nenhum slot OSD livre para '{owner}' (slots 1..{max(0, num_slots - 1)} ocupados)."
    )


def increment_osd_frame(buf: MutableBuffer) -> int:
    """Incrementa atomicamente em 32 bits o contador dwOSDFrame no buffer."""
    if len(buf) < HEADER_SIZE:
        raise RtssInvalidHeaderError("Buffer insuficiente para atualizar dwOSDFrame.")
    (current_frame,) = struct.unpack_from("<I", buf, OSD_FRAME_OFFSET)
    next_frame = (current_frame + 1) & 0xFFFFFFFF
    struct.pack_into("<I", buf, OSD_FRAME_OFFSET, next_frame)
    return next_frame


def write_osd_slot(
    buf: MutableBuffer,
    text: str,
    owner: str = DEFAULT_OSD_OWNER,
    encoding: str = DEFAULT_ENCODING,
) -> int:
    """Escreve texto OSD com truncamento seguro no slot do owner e incrementa dwOSDFrame."""
    _validate_owner_name(owner, encoding=encoding)
    header = parse_header(buf)
    validate_buffer_bounds(buf, header)

    slot_idx = find_osd_slot(buf, header, owner=owner, encoding=encoding)
    slot_offset = calculate_slot_offset(header, slot_idx)

    osd_bytes = encode_c_string_field(text, OSD_TEXT_SIZE, encoding=encoding)
    owner_bytes = encode_c_string_field(owner, OSD_OWNER_SIZE, encoding=encoding)

    buf[slot_offset + OSD_TEXT_OFFSET : slot_offset + OSD_TEXT_OFFSET + OSD_TEXT_SIZE] = osd_bytes
    buf[slot_offset + OSD_OWNER_OFFSET : slot_offset + OSD_OWNER_OFFSET + OSD_OWNER_SIZE] = (
        owner_bytes
    )

    if supports_extended_osd(header):
        osd_ex_bytes = encode_c_string_field(text, OSD_EX_TEXT_SIZE, encoding=encoding)
        ex_start = slot_offset + OSD_EX_TEXT_OFFSET
        buf[ex_start : ex_start + OSD_EX_TEXT_SIZE] = osd_ex_bytes

    increment_osd_frame(buf)
    return slot_idx


def clear_osd_slot(
    buf: MutableBuffer,
    owner: str = DEFAULT_OSD_OWNER,
    slot_index: int | None = None,
    encoding: str = DEFAULT_ENCODING,
) -> bool:
    """Zera szOSD, szOSDEx (se suportado) e szOSDOwner do slot do owner e avança dwOSDFrame."""
    _validate_owner_name(owner, encoding=encoding)
    header = parse_header(buf)
    validate_buffer_bounds(buf, header)

    num_slots = int(header.dwOSDArrSize)
    target_slot: int | None = None

    if (
        slot_index is not None
        and 0 <= slot_index < num_slots
        and read_slot_owner(buf, header, slot_index, encoding=encoding) == owner
    ):
        target_slot = slot_index
    else:
        for idx in range(num_slots):
            if read_slot_owner(buf, header, idx, encoding=encoding) == owner:
                target_slot = idx
                break

    if target_slot is None:
        return False

    slot_offset = calculate_slot_offset(header, target_slot)
    buf[slot_offset + OSD_TEXT_OFFSET : slot_offset + OSD_TEXT_OFFSET + OSD_TEXT_SIZE] = (
        b"\x00" * OSD_TEXT_SIZE
    )
    buf[slot_offset + OSD_OWNER_OFFSET : slot_offset + OSD_OWNER_OFFSET + OSD_OWNER_SIZE] = (
        b"\x00" * OSD_OWNER_SIZE
    )

    if supports_extended_osd(header):
        ex_start = slot_offset + OSD_EX_TEXT_OFFSET
        buf[ex_start : ex_start + OSD_EX_TEXT_SIZE] = b"\x00" * OSD_EX_TEXT_SIZE

    increment_osd_frame(buf)
    return True


# ---------------------------------------------------------------------------
# Camada Win32 (ctypes kernel32)
# ---------------------------------------------------------------------------


class _Kernel32Api(Protocol):
    """Assinaturas mínimas de kernel32 utilizadas para File Mapping."""

    def OpenFileMappingW(
        self,
        dwDesiredAccess: int,
        bInheritHandle: bool,
        lpName: str,
    ) -> int | None: ...

    def MapViewOfFile(
        self,
        hFileMappingObject: int,
        dwDesiredAccess: int,
        dwFileOffsetHigh: int,
        dwFileOffsetLow: int,
        dwNumberOfBytesToMap: int,
    ) -> int | None: ...

    def UnmapViewOfFile(self, lpBaseAddress: int) -> int: ...

    def CloseHandle(self, hObject: int) -> int: ...


_kernel32_lock = threading.Lock()
_kernel32_instance: _Kernel32Api | None = None


def _get_kernel32() -> _Kernel32Api:
    """Inicializa kernel32 com argtypes e restype seguros para ponteiros 64-bit."""
    global _kernel32_instance
    if _kernel32_instance is not None:
        return _kernel32_instance

    with _kernel32_lock:
        if _kernel32_instance is not None:
            return _kernel32_instance

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        k32.OpenFileMappingW.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        k32.OpenFileMappingW.restype = wintypes.HANDLE

        k32.MapViewOfFile.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_size_t,
        ]
        k32.MapViewOfFile.restype = ctypes.c_void_p

        k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        k32.UnmapViewOfFile.restype = wintypes.BOOL

        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        _kernel32_instance = k32
        return _kernel32_instance


class Win32RtssMapping:
    """Gerencia o ciclo de vida Win32 (HANDLE + ponteiro 64-bit MapViewOfFile)."""

    def __init__(
        self,
        *,
        kernel32: _Kernel32Api,
        handle: int,
        view_addr: int,
        raw_array: ctypes.Array[ctypes.c_ubyte],
        raw_mv: memoryview,
        mv: memoryview,
    ) -> None:
        self._k32 = kernel32
        self._handle: int = handle
        self._view_addr: int = view_addr
        self._raw_array: ctypes.Array[ctypes.c_ubyte] | None = raw_array
        self._raw_mv: memoryview | None = raw_mv
        self._mv: memoryview | None = mv
        self._closed = False

    @property
    def buffer(self) -> memoryview:
        """Retorna memoryview mutável (formato 'B') sobre a região mapeada."""
        if self._closed or self._mv is None:
            raise RtssDisconnectedError("Mapeamento Win32 já foi liberado.")
        return self._mv

    def close(self) -> None:
        """Libera memoryviews, desmapeia a view e fecha o HANDLE de forma idempotente."""
        if self._closed:
            return
        self._closed = True
        try:
            if self._mv is not None:
                self._mv.release()
                self._mv = None
            if self._raw_mv is not None:
                self._raw_mv.release()
                self._raw_mv = None
            self._raw_array = None
        finally:
            try:
                if self._view_addr:
                    if not self._k32.UnmapViewOfFile(self._view_addr):
                        logger.warning(
                            "UnmapViewOfFile retornou falso (erro Win32=%d).",
                            ctypes.get_last_error(),
                        )
                    self._view_addr = 0
            finally:
                if self._handle:
                    if not self._k32.CloseHandle(self._handle):
                        logger.warning(
                            "CloseHandle retornou falso (erro Win32=%d).",
                            ctypes.get_last_error(),
                        )
                    self._handle = 0


def open_win32_rtss_mapping(
    mapping_name: str = RTSS_MAPPING_NAME,
    *,
    kernel32: _Kernel32Api | None = None,
) -> Win32RtssMapping | None:
    """Abre RTSSSharedMemoryV2 em duas etapas para garantir limites exatos da view.

    Retorna None se o RTSS não estiver em execução ou estiver encerrando ('DEAD').
    Levanta RtssError se o mapeamento existir mas for inválido ou inacessível.
    """
    k32 = kernel32 if kernel32 is not None else _get_kernel32()
    handle = k32.OpenFileMappingW(FILE_MAP_ALL_ACCESS, False, mapping_name)
    if not handle:
        return None

    view_addr: int | None = None
    handed_off = False
    try:
        header_addr = k32.MapViewOfFile(handle, FILE_MAP_ALL_ACCESS, 0, 0, HEADER_SIZE)
        if not header_addr:
            err_code = ctypes.get_last_error()
            raise RtssError(f"MapViewOfFile do cabeçalho falhou (erro Win32={err_code}).")

        try:
            header_bytes = ctypes.string_at(header_addr, HEADER_SIZE)
        finally:
            k32.UnmapViewOfFile(header_addr)

        try:
            header = parse_header(header_bytes)
        except RtssDisconnectedError:
            return None

        required_size = compute_required_buffer_size(header)
        view_addr = k32.MapViewOfFile(handle, FILE_MAP_ALL_ACCESS, 0, 0, required_size)
        if not view_addr:
            err_code = ctypes.get_last_error()
            raise RtssError(
                f"MapViewOfFile ({required_size} bytes) falhou (erro Win32={err_code})."
            )

        raw_array = (ctypes.c_ubyte * required_size).from_address(view_addr)
        raw_mv = memoryview(raw_array)
        mv = raw_mv.cast("B")
        mapping = Win32RtssMapping(
            kernel32=k32,
            handle=handle,
            view_addr=view_addr,
            raw_array=raw_array,
            raw_mv=raw_mv,
            mv=mv,
        )
        handed_off = True
        return mapping
    finally:
        if not handed_off:
            try:
                if view_addr:
                    k32.UnmapViewOfFile(view_addr)
            finally:
                k32.CloseHandle(handle)


# ---------------------------------------------------------------------------
# Implementação do contrato OsdBackend
# ---------------------------------------------------------------------------


class RtssOsdBackend:
    """Backend de OSD para RivaTuner Statistics Server com isolamento de falhas e backoff."""

    def __init__(
        self,
        *,
        owner: str = DEFAULT_OSD_OWNER,
        mapping_name: str = RTSS_MAPPING_NAME,
        encoding: str = DEFAULT_ENCODING,
        backoff_schedule: tuple[float, ...] = BACKOFF_SCHEDULE,
        mapping_opener: Callable[[], SharedMemoryMapping | None] | None = None,
        monotonic_fn: Callable[[], float] = time.monotonic,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        _validate_owner_name(owner, encoding=encoding)
        if not backoff_schedule:
            raise ValueError("backoff_schedule não pode ser vazio.")

        self._owner = owner
        self._mapping_name = mapping_name
        self._encoding = encoding
        self._backoff_schedule = backoff_schedule
        self._mapping_opener: Callable[[], SharedMemoryMapping | None] = (
            mapping_opener
            if mapping_opener is not None
            else lambda: open_win32_rtss_mapping(self._mapping_name)
        )
        self._monotonic_fn = monotonic_fn
        self._time_fn = time_fn

        self._lock = threading.RLock()
        self._mapping: SharedMemoryMapping | None = None
        self._owned_slot: int | None = None
        self._last_ok_ts: float | None = None
        self._backoff_attempt = 0
        self._next_retry_mono = 0.0
        self._atexit_registered = False
        self._atexit_cb: Callable[[], Any] | None = None
        self._health = BackendHealth(
            status=BackendStatus.STARTING,
            message="Backend RTSS OSD aguardando inicialização.",
            last_ok_ts=None,
        )

    def _register_atexit(self) -> None:
        """Registra callback fraco em atexit para limpeza garantida do slot OSD."""
        if self._atexit_registered:
            return
        weak_self = weakref.ref(self)

        def _on_exit() -> None:
            instance = weak_self()
            if instance is not None:
                instance.release()

        self._atexit_cb = _on_exit
        atexit.register(_on_exit)
        self._atexit_registered = True

    def _unregister_atexit(self) -> None:
        """Remove callback de atexit após liberação explícita."""
        if self._atexit_registered and self._atexit_cb is not None:
            atexit.unregister(self._atexit_cb)
        self._atexit_registered = False
        self._atexit_cb = None

    def _schedule_backoff(self, status: BackendStatus, reason: str) -> None:
        """Calcula próximo atraso escalonado (1s, 2s, 5s, máx. 10s) e atualiza saúde."""
        idx = min(self._backoff_attempt, len(self._backoff_schedule) - 1)
        delay = float(self._backoff_schedule[idx])
        self._backoff_attempt += 1
        self._next_retry_mono = self._monotonic_fn() + delay
        self._health = BackendHealth(
            status=status,
            message=f"{reason} (reconexão em {delay:g}s)",
            last_ok_ts=self._last_ok_ts,
        )

    def _close_mapping_only(self) -> None:
        """Fecha handle/view atuais sem tentar escrever na memória."""
        mapping = self._mapping
        self._mapping = None
        self._owned_slot = None
        if mapping is not None:
            try:
                mapping.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Erro ao fechar mapeamento RTSS: %s", exc)

    def _try_connect(self) -> bool:
        """Tenta abrir e validar a memória compartilhada do RTSS."""
        self._close_mapping_only()
        mapping: SharedMemoryMapping | None = None
        try:
            mapping = self._mapping_opener()
            if mapping is None:
                self._schedule_backoff(
                    BackendStatus.DISCONNECTED,
                    f"Memória '{self._mapping_name}' indisponível (RTSS fechado)",
                )
                logger.debug("RTSS não encontrado ao abrir '%s'.", self._mapping_name)
                return False

            header = parse_header(mapping.buffer)
            validate_buffer_bounds(mapping.buffer, header)
        except RtssDisconnectedError as exc:
            if mapping is not None:
                try:
                    mapping.close()
                except Exception as close_exc:  # noqa: BLE001
                    logger.warning("Erro ao fechar mapeamento parcial RTSS: %s", close_exc)
            self._schedule_backoff(BackendStatus.DISCONNECTED, str(exc))
            logger.info("RTSS em encerramento durante conexão: %s", exc)
            return False
        except Exception as exc:  # noqa: BLE001
            if mapping is not None:
                try:
                    mapping.close()
                except Exception as close_exc:  # noqa: BLE001
                    logger.warning("Erro ao fechar mapeamento inválido RTSS: %s", close_exc)
            self._schedule_backoff(BackendStatus.ERROR, f"Falha ao abrir RTSS: {exc}")
            logger.error("Erro ao conectar ao RTSSSharedMemoryV2: %s", exc)
            return False

        self._mapping = mapping
        self._backoff_attempt = 0
        self._next_retry_mono = 0.0
        self._last_ok_ts = self._time_fn()
        self._register_atexit()
        self._health = BackendHealth(
            status=BackendStatus.OK,
            message=f"Conectado ao RTSS (v0x{header.dwVersion:08X}).",
            last_ok_ts=self._last_ok_ts,
        )
        logger.info(
            "Conectado ao RTSSSharedMemoryV2 (versão=0x%08X, slots=%d, entry_size=%d).",
            header.dwVersion,
            header.dwOSDArrSize,
            header.dwOSDEntrySize,
        )
        return True

    def open(self) -> None:
        """Abre a sessão de memória compartilhada com o RTSS (nunca levanta exceção)."""
        with self._lock:
            if self._mapping is not None:
                try:
                    header = parse_header(self._mapping.buffer)
                    validate_buffer_bounds(self._mapping.buffer, header)
                    return
                except Exception:  # noqa: BLE001
                    self._close_mapping_only()

            self._backoff_attempt = 0
            self._next_retry_mono = 0.0
            self._try_connect()

    def update(self, text: str) -> None:
        """Atualiza o texto do OSD no RTSS, reconectando automaticamente com backoff."""
        with self._lock:
            if self._mapping is None:
                if self._monotonic_fn() < self._next_retry_mono:
                    return
                if not self._try_connect():
                    return

            assert self._mapping is not None
            try:
                slot_idx = write_osd_slot(
                    self._mapping.buffer,
                    text=text,
                    owner=self._owner,
                    encoding=self._encoding,
                )
            except RtssDisconnectedError as exc:
                logger.info("RTSS desconectado durante update (%s); tentando reabrir.", exc)
                self._close_mapping_only()
                if not self._try_connect():
                    return
                assert self._mapping is not None
                try:
                    slot_idx = write_osd_slot(
                        self._mapping.buffer,
                        text=text,
                        owner=self._owner,
                        encoding=self._encoding,
                    )
                except Exception as retry_exc:  # noqa: BLE001
                    self._handle_write_exception(retry_exc)
                    return
            except Exception as exc:  # noqa: BLE001
                self._handle_write_exception(exc)
                return

            self._owned_slot = slot_idx
            self._last_ok_ts = self._time_fn()
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message=f"OSD atualizado no slot {slot_idx}.",
                last_ok_ts=self._last_ok_ts,
            )

    def _handle_write_exception(self, exc: Exception) -> None:
        """Trata falhas de escrita sem derrubar o processo."""
        if isinstance(exc, RtssNoFreeSlotError):
            self._owned_slot = None
            self._health = BackendHealth(
                status=BackendStatus.ERROR,
                message=str(exc),
                last_ok_ts=self._last_ok_ts,
            )
            logger.warning("Sem slots livres no RTSS: %s", exc)
            return

        if isinstance(exc, RtssDisconnectedError):
            self._close_mapping_only()
            self._schedule_backoff(BackendStatus.DISCONNECTED, str(exc))
            logger.info("RTSS desconectado: %s", exc)
            return

        self._close_mapping_only()
        self._schedule_backoff(BackendStatus.ERROR, f"Erro ao atualizar OSD: {exc}")
        logger.error("Erro ao atualizar memória do RTSS: %s", exc)

    def release(self) -> None:
        """Limpa o próprio slot OSD, incrementa dwOSDFrame e libera handles Win32."""
        with self._lock:
            mapping = self._mapping
            slot_to_clear = self._owned_slot
            self._mapping = None
            self._owned_slot = None
            try:
                if mapping is not None:
                    try:
                        cleared = clear_osd_slot(
                            mapping.buffer,
                            owner=self._owner,
                            slot_index=slot_to_clear,
                            encoding=self._encoding,
                        )
                        if cleared:
                            logger.info("Slot OSD de '%s' limpo no RTSS.", self._owner)
                    except RtssDisconnectedError:
                        logger.debug("RTSS já encerrado durante release(); pulando limpeza.")
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Não foi possível limpar slot OSD no release(): %s", exc)
            finally:
                if mapping is not None:
                    try:
                        mapping.close()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Erro ao liberar handles Win32 do RTSS: %s", exc)
                self._unregister_atexit()
                self._backoff_attempt = 0
                self._next_retry_mono = 0.0
                self._health = BackendHealth(
                    status=BackendStatus.DISCONNECTED,
                    message="Sessão RTSS OSD liberada.",
                    last_ok_ts=self._last_ok_ts,
                )

    def health(self) -> BackendHealth:
        """Retorna o último estado de saúde conhecido do backend."""
        with self._lock:
            return self._health
