"""Testes unitários para o backend OSD do RTSS (memória compartilhada binária)."""

from __future__ import annotations

import ctypes
import struct

import pytest

from backends.osd_rtss import (
    HEADER_SIZE,
    OSD_EX_MIN_ENTRY_SIZE,
    OSD_EX_TEXT_OFFSET,
    OSD_EX_TEXT_SIZE,
    OSD_MIN_ENTRY_SIZE,
    OSD_OWNER_OFFSET,
    OSD_OWNER_SIZE,
    OSD_TEXT_OFFSET,
    OSD_TEXT_SIZE,
    RTSS_EXTENDED_OSD_MIN_VERSION,
    RTSS_MIN_VERSION,
    RTSS_SIGNATURE_DEAD,
    RTSS_SIGNATURE_V2,
    RtssDisconnectedError,
    RtssInvalidHeaderError,
    RtssNoFreeSlotError,
    RtssOsdBackend,
    RtssSharedMemoryHeader,
    calculate_slot_offset,
    clear_osd_slot,
    encode_c_string_field,
    find_osd_slot,
    increment_osd_frame,
    open_win32_rtss_mapping,
    parse_header,
    read_slot_owner,
    read_slot_text,
    write_osd_slot,
)
from core.interfaces import OsdBackend
from core.models import BackendStatus
from tools import osd_test


def _make_rtss_buffer(
    *,
    signature: int = RTSS_SIGNATURE_V2,
    version: int = RTSS_EXTENDED_OSD_MIN_VERSION,
    osd_entry_size: int = OSD_EX_MIN_ENTRY_SIZE,
    osd_arr_offset: int = 256,
    osd_arr_size: int = 8,
    osd_frame: int = 10,
    extra_tail_bytes: int = 0,
) -> bytearray:
    """Constrói um bytearray simulando a memória compartilhada RTSSSharedMemoryV2."""
    total_size = max(HEADER_SIZE, osd_arr_offset + osd_arr_size * osd_entry_size) + extra_tail_bytes
    buf = bytearray(total_size)
    header = RtssSharedMemoryHeader(
        dwSignature=signature,
        dwVersion=version,
        dwAppEntrySize=0,
        dwAppArrOffset=0,
        dwAppArrSize=0,
        dwOSDEntrySize=osd_entry_size,
        dwOSDArrOffset=osd_arr_offset,
        dwOSDArrSize=osd_arr_size,
        dwOSDFrame=osd_frame,
    )
    buf[:HEADER_SIZE] = bytes(header)
    return buf


def _seed_slot(
    buf: bytearray,
    slot_index: int,
    *,
    owner: str,
    text: str = "",
) -> None:
    """Preenche diretamente um slot no buffer de teste para preparar cenários."""
    header = parse_header(buf)
    slot_off = calculate_slot_offset(header, slot_index)
    buf[slot_off + OSD_TEXT_OFFSET : slot_off + OSD_TEXT_OFFSET + OSD_TEXT_SIZE] = (
        encode_c_string_field(text, OSD_TEXT_SIZE)
    )
    buf[slot_off + OSD_OWNER_OFFSET : slot_off + OSD_OWNER_OFFSET + OSD_OWNER_SIZE] = (
        encode_c_string_field(owner, OSD_OWNER_SIZE)
    )


class FakeSharedMemoryMapping:
    """Mapeamento em memória pura (bytearray/memoryview) para testes de ciclo de vida."""

    def __init__(self, buf: bytearray) -> None:
        self.raw = buf
        self._mv = memoryview(self.raw)
        self.closed = False

    @property
    def buffer(self) -> memoryview:
        if self.closed:
            raise RtssDisconnectedError("Mapeamento fake já fechado.")
        return self._mv

    def close(self) -> None:
        self.closed = True


class FakeClock:
    """Relógio determinístico para validar backoff escalonado sem sleep."""

    def __init__(self, start_mono: float = 100.0, start_wall: float = 1_700_000_000.0) -> None:
        self.mono = start_mono
        self.wall = start_wall

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds


# ---------------------------------------------------------------------------
# Testes de cabeçalho, assinatura e cálculo dinâmico de offsets
# ---------------------------------------------------------------------------


def test_parse_header_valid_signature_and_little_endian_bytes() -> None:
    buf = _make_rtss_buffer(osd_arr_offset=4376, osd_arr_size=8, osd_frame=42)
    # Em little-endian x86/x64, DWORD 0x52545353 ('RTSS' no MSVC) fica b"SSTR" em memória
    assert bytes(buf[:4]) == b"SSTR"

    header = parse_header(buf)
    assert header.dwSignature == RTSS_SIGNATURE_V2
    assert header.dwVersion == RTSS_EXTENDED_OSD_MIN_VERSION
    assert header.dwOSDArrOffset == 4376
    assert header.dwOSDArrSize == 8
    assert header.dwOSDFrame == 42


def test_parse_header_rejects_invalid_signatures_and_versions() -> None:
    with pytest.raises(RtssInvalidHeaderError, match="menor que o cabeçalho"):
        parse_header(bytearray(12))

    dead_buf = _make_rtss_buffer(signature=RTSS_SIGNATURE_DEAD)
    with pytest.raises(RtssDisconnectedError, match="DEAD"):
        parse_header(dead_buf)

    # Bytes b"RTSS" literais = 0x53535452 != 0x52545353
    inverted_sig = struct.unpack("<I", b"RTSS")[0]
    bad_sig_buf = _make_rtss_buffer(signature=inverted_sig)
    with pytest.raises(RtssInvalidHeaderError, match="Assinatura RTSS inválida"):
        parse_header(bad_sig_buf)

    old_ver_buf = _make_rtss_buffer(version=0x00010005)
    with pytest.raises(RtssInvalidHeaderError, match="Versão RTSS não suportada"):
        parse_header(old_ver_buf)

    tiny_entry_buf = _make_rtss_buffer(osd_entry_size=256)
    with pytest.raises(RtssInvalidHeaderError, match="dwOSDEntrySize inválido"):
        parse_header(tiny_entry_buf)

    bad_offset_buf = _make_rtss_buffer(osd_arr_offset=16)
    with pytest.raises(RtssInvalidHeaderError, match="dwOSDArrOffset inválido"):
        parse_header(bad_offset_buf)

    huge_slots_buf = _make_rtss_buffer(osd_arr_size=1024, osd_entry_size=512)
    with pytest.raises(RtssInvalidHeaderError, match="dwOSDArrSize excede"):
        parse_header(huge_slots_buf)


def test_dynamic_slot_offset_uses_header_fields_without_magic_numbers() -> None:
    # Offset não-usual (8192) e entry_size maior que 4608 (ex.: campos extras futuros = 5120)
    buf = _make_rtss_buffer(osd_arr_offset=8192, osd_entry_size=5120, osd_arr_size=4)
    slot_idx = write_osd_slot(buf, "CPU 55C", owner="HwPanel")
    assert slot_idx == 1

    expected_slot_1_offset = 8192 + 1 * 5120
    assert buf[expected_slot_1_offset : expected_slot_1_offset + 8] == b"CPU 55C\x00"


# ---------------------------------------------------------------------------
# Testes de alocação de slot (preservação do slot 0, reuso e slots esgotados)
# ---------------------------------------------------------------------------


def test_slot_allocation_preserves_slot_0_occupied_by_afterburner() -> None:
    buf = _make_rtss_buffer(osd_arr_size=4)
    _seed_slot(buf, 0, owner="MSI Afterburner", text="GPU 70C 120 FPS")

    allocated = write_osd_slot(buf, "CPU 58C | RAM 14.2GB", owner="HwPanel")
    assert allocated == 1

    header = parse_header(buf)
    # Slot 0 permanece 100% intacto para o MSI Afterburner
    assert read_slot_owner(buf, header, 0) == "MSI Afterburner"
    assert read_slot_text(buf, header, 0) == "GPU 70C 120 FPS"
    # Slot 1 pertence ao HwPanel
    assert read_slot_owner(buf, header, 1) == "HwPanel"
    assert read_slot_text(buf, header, 1) == "CPU 58C | RAM 14.2GB"
    assert read_slot_text(buf, header, 1, extended=True) == "CPU 58C | RAM 14.2GB"


def test_slot_allocation_never_claims_slot_0_even_when_slot_0_is_empty() -> None:
    buf = _make_rtss_buffer(osd_arr_size=4)
    header = parse_header(buf)
    assert read_slot_owner(buf, header, 0) == ""

    allocated = find_osd_slot(buf, header, owner="HwPanel")
    assert allocated == 1


def test_slot_allocation_reuses_existing_hwpanel_slot() -> None:
    buf = _make_rtss_buffer(osd_arr_size=6)
    _seed_slot(buf, 0, owner="RTSS")
    # Slots 1 e 2 estão livres, mas HwPanel já possui o slot 3 de atualização anterior
    _seed_slot(buf, 3, owner="HwPanel", text="Texto antigo")

    allocated = write_osd_slot(buf, "Texto novo", owner="HwPanel")
    assert allocated == 3

    header = parse_header(buf)
    assert read_slot_owner(buf, header, 1) == ""
    assert read_slot_owner(buf, header, 2) == ""
    assert read_slot_owner(buf, header, 3) == "HwPanel"
    assert read_slot_text(buf, header, 3) == "Texto novo"


def test_all_slots_full_raises_and_does_not_corrupt_buffer() -> None:
    buf = _make_rtss_buffer(osd_arr_size=3, osd_frame=77)
    # Slot 0 livre, mas slots 1 e 2 ocupados: ainda assim slot 0 NÃO pode ser invadido!
    _seed_slot(buf, 1, owner="HWiNFO64", text="Sensores HWiNFO")
    _seed_slot(buf, 2, owner="CapFrameX", text="Frametime")
    snapshot_before = bytes(buf)

    with pytest.raises(RtssNoFreeSlotError):
        write_osd_slot(buf, "Tentativa HwPanel", owner="HwPanel")

    assert bytes(buf) == snapshot_before


# ---------------------------------------------------------------------------
# Testes de truncamento seguro, terminador nulo e limpeza residual
# ---------------------------------------------------------------------------


def test_safe_truncation_in_szosd_and_szosdex_without_neighbor_corruption() -> None:
    # Slot 0, Slot 1 (alvo) e Slot 2 (vizinho preenchido com sentinela 0xAA)
    buf = _make_rtss_buffer(
        version=RTSS_EXTENDED_OSD_MIN_VERSION,
        osd_entry_size=OSD_EX_MIN_ENTRY_SIZE,
        osd_arr_size=3,
    )
    header = parse_header(buf)
    slot_2_offset = calculate_slot_offset(header, 2)
    buf[slot_2_offset : slot_2_offset + OSD_EX_MIN_ENTRY_SIZE] = b"\xaa" * OSD_EX_MIN_ENTRY_SIZE

    long_text = "X" * 5000  # excede tanto 255 quanto 4095 bytes
    slot_idx = write_osd_slot(memoryview(buf), long_text, owner="HwPanel")
    assert slot_idx == 1

    slot_1_offset = calculate_slot_offset(header, 1)

    # 1) szOSD: 255 bytes 'X' + '\x00' no índice 255
    sz_osd_raw = bytes(buf[slot_1_offset : slot_1_offset + OSD_TEXT_SIZE])
    assert len(sz_osd_raw) == 256
    assert sz_osd_raw[:255] == b"X" * 255
    assert sz_osd_raw[255] == 0

    # 2) szOSDOwner logo após szOSD não foi invadido
    assert read_slot_owner(buf, header, 1) == "HwPanel"
    owner_raw = bytes(
        buf[slot_1_offset + OSD_OWNER_OFFSET : slot_1_offset + OSD_OWNER_OFFSET + OSD_OWNER_SIZE]
    )
    assert owner_raw.startswith(b"HwPanel\x00")
    assert owner_raw[7:] == b"\x00" * (OSD_OWNER_SIZE - 7)

    # 3) szOSDEx: 4095 bytes 'X' + '\x00' no índice 4095
    ex_start = slot_1_offset + OSD_EX_TEXT_OFFSET
    sz_osd_ex_raw = bytes(buf[ex_start : ex_start + OSD_EX_TEXT_SIZE])
    assert len(sz_osd_ex_raw) == 4096
    assert sz_osd_ex_raw[:4095] == b"X" * 4095
    assert sz_osd_ex_raw[4095] == 0

    # 4) Slot 2 vizinho permanece 100% intacto com sentinela 0xAA
    assert bytes(buf[slot_2_offset : slot_2_offset + OSD_EX_MIN_ENTRY_SIZE]) == (
        b"\xaa" * OSD_EX_MIN_ENTRY_SIZE
    )


def test_v20_without_szosdex_does_not_write_beyond_512_bytes() -> None:
    buf = _make_rtss_buffer(
        version=RTSS_MIN_VERSION,
        osd_entry_size=OSD_MIN_ENTRY_SIZE,
        osd_arr_size=3,
    )
    header = parse_header(buf)
    slot_2_offset = calculate_slot_offset(header, 2)
    buf[slot_2_offset : slot_2_offset + OSD_MIN_ENTRY_SIZE] = b"\xbb" * OSD_MIN_ENTRY_SIZE

    slot_idx = write_osd_slot(buf, "Y" * 600, owner="HwPanel")
    assert slot_idx == 1
    assert read_slot_text(buf, header, 1) == "Y" * 255
    assert bytes(buf[slot_2_offset : slot_2_offset + OSD_MIN_ENTRY_SIZE]) == (
        b"\xbb" * OSD_MIN_ENTRY_SIZE
    )


def test_shorter_update_zeroes_residual_bytes() -> None:
    buf = _make_rtss_buffer(osd_arr_size=3)
    write_osd_slot(buf, "A" * 200, owner="HwPanel")
    write_osd_slot(buf, "FPS 144", owner="HwPanel")

    header = parse_header(buf)
    slot_1_offset = calculate_slot_offset(header, 1)
    sz_osd_raw = bytes(buf[slot_1_offset : slot_1_offset + OSD_TEXT_SIZE])
    assert sz_osd_raw[:7] == b"FPS 144"
    assert sz_osd_raw[7:] == b"\x00" * (OSD_TEXT_SIZE - 7)

    ex_start = slot_1_offset + OSD_EX_TEXT_OFFSET
    sz_osd_ex_raw = bytes(buf[ex_start : ex_start + OSD_EX_TEXT_SIZE])
    assert sz_osd_ex_raw[:7] == b"FPS 144"
    assert sz_osd_ex_raw[7:] == b"\x00" * (OSD_EX_TEXT_SIZE - 7)


# ---------------------------------------------------------------------------
# Testes de incremento de dwOSDFrame e limpeza de slot
# ---------------------------------------------------------------------------


def test_osd_frame_increments_on_write_clear_and_wraps_32bit() -> None:
    buf = _make_rtss_buffer(osd_frame=0xFFFFFFFE, osd_arr_size=3)

    write_osd_slot(buf, "Frame 1", owner="HwPanel")
    assert parse_header(buf).dwOSDFrame == 0xFFFFFFFF

    # Wrap-around 32-bit limpo
    write_osd_slot(buf, "Frame 2", owner="HwPanel")
    assert parse_header(buf).dwOSDFrame == 0

    cleared = clear_osd_slot(buf, owner="HwPanel")
    assert cleared is True
    assert parse_header(buf).dwOSDFrame == 1

    # Segunda limpeza quando já não há slot não altera dwOSDFrame
    assert clear_osd_slot(buf, owner="HwPanel") is False
    assert parse_header(buf).dwOSDFrame == 1
    assert increment_osd_frame(buf) == 2


# ---------------------------------------------------------------------------
# Testes do RtssOsdBackend (contrato, ciclo de vida, falhas e backoff)
# ---------------------------------------------------------------------------


def test_backend_implements_protocol_lifecycle_and_clean_release() -> None:
    buf = _make_rtss_buffer(osd_arr_size=4, osd_frame=5)
    _seed_slot(buf, 0, owner="MSI Afterburner", text="Afterburner OSD")
    fake_mapping = FakeSharedMemoryMapping(buf)
    clock = FakeClock()

    backend = RtssOsdBackend(
        mapping_opener=lambda: fake_mapping,
        monotonic_fn=clock.monotonic,
        time_fn=clock.time,
    )
    assert isinstance(backend, OsdBackend)
    assert backend.health().status == BackendStatus.STARTING

    backend.open()
    assert backend.health().status == BackendStatus.OK
    assert backend.health().last_ok_ts == clock.time()

    clock.advance(1.0)
    backend.update("CPU 52C | GPU 61C")
    assert backend.health().status == BackendStatus.OK
    assert backend.health().last_ok_ts == clock.time()

    header = parse_header(buf)
    assert header.dwOSDFrame == 6
    assert read_slot_owner(buf, header, 1) == "HwPanel"
    assert read_slot_text(buf, header, 1) == "CPU 52C | GPU 61C"
    assert read_slot_text(buf, header, 1, extended=True) == "CPU 52C | GPU 61C"

    # release() zera completamente o slot 1, avança dwOSDFrame, preserva slot 0 e fecha view
    backend.release()
    assert fake_mapping.closed is True
    assert backend.health().status == BackendStatus.DISCONNECTED

    header_after = parse_header(buf)
    assert header_after.dwOSDFrame == 7
    slot_1_off = calculate_slot_offset(header_after, 1)
    assert bytes(buf[slot_1_off : slot_1_off + OSD_EX_MIN_ENTRY_SIZE]) == (
        b"\x00" * OSD_EX_MIN_ENTRY_SIZE
    )
    assert read_slot_owner(buf, header_after, 0) == "MSI Afterburner"

    # Idempotência de release()
    backend.release()
    assert parse_header(buf).dwOSDFrame == 7


def test_backend_reconnection_backoff_1_2_5_10_and_recovery() -> None:
    clock = FakeClock(start_mono=0.0)
    current_buf: bytearray | None = None
    open_attempts: list[float] = []

    def opener() -> FakeSharedMemoryMapping | None:
        open_attempts.append(clock.monotonic())
        if current_buf is None:
            return None
        return FakeSharedMemoryMapping(current_buf)

    backend = RtssOsdBackend(
        mapping_opener=opener,
        monotonic_fn=clock.monotonic,
        time_fn=clock.time,
    )

    # Tentativa 1 em t=0.0s falha -> agenda backoff de 1s (próxima em t=1.0s)
    backend.open()
    assert backend.health().status == BackendStatus.DISCONNECTED
    assert open_attempts == [0.0]

    # Antes de 1.0s não tenta reconectar
    clock.advance(0.9)
    backend.update("Teste")
    assert open_attempts == [0.0]

    # Em t=1.0s -> tentativa 2 falha -> agenda backoff de 2s (próxima em t=3.0s)
    clock.advance(0.1)
    backend.update("Teste")
    assert open_attempts == [0.0, 1.0]

    clock.advance(1.9)
    backend.update("Teste")
    assert open_attempts == [0.0, 1.0]

    # Em t=3.0s -> tentativa 3 falha -> agenda backoff de 5s (próxima em t=8.0s)
    clock.advance(0.1)
    backend.update("Teste")
    assert open_attempts == [0.0, 1.0, 3.0]

    clock.advance(4.9)
    backend.update("Teste")
    assert open_attempts == [0.0, 1.0, 3.0]

    # Em t=8.0s -> tentativa 4 falha -> agenda backoff de 10s (próxima em t=18.0s)
    clock.advance(0.1)
    backend.update("Teste")
    assert open_attempts == [0.0, 1.0, 3.0, 8.0]

    # Em t=18.0s -> tentativa 5 falha -> backoff trava no máximo de 10s (próxima em t=28.0s)
    clock.advance(10.0)
    backend.update("Teste")
    assert open_attempts == [0.0, 1.0, 3.0, 8.0, 18.0]

    clock.advance(9.5)
    backend.update("Teste")
    assert len(open_attempts) == 5

    # RTSS é aberto pelo usuário antes de t=28.0s
    current_buf = _make_rtss_buffer(osd_arr_size=4, osd_frame=0)
    clock.advance(0.5)  # t=28.0s
    backend.update("RTSS Reconectado!")

    assert open_attempts == [0.0, 1.0, 3.0, 8.0, 18.0, 28.0]
    assert backend.health().status == BackendStatus.OK
    header = parse_header(current_buf)
    assert header.dwOSDFrame == 1
    assert read_slot_text(current_buf, header, 1) == "RTSS Reconectado!"

    backend.release()


def test_backend_detects_rtss_close_and_reopen_during_execution() -> None:
    clock = FakeClock(start_mono=0.0)
    buf_first = _make_rtss_buffer(osd_arr_size=4, osd_frame=1)
    active_mapping: FakeSharedMemoryMapping | None = FakeSharedMemoryMapping(buf_first)

    backend = RtssOsdBackend(
        mapping_opener=lambda: active_mapping,
        monotonic_fn=clock.monotonic,
        time_fn=clock.time,
    )

    backend.open()
    backend.update("Sessão 1")
    assert backend.health().status == BackendStatus.OK
    first_mapping_ref = active_mapping
    assert first_mapping_ref is not None

    # Usuário fecha o RTSS: o RTSS grava assinatura 'DEAD' na seção antiga e encerra
    struct.pack_into("<I", buf_first, 0, RTSS_SIGNATURE_DEAD)
    active_mapping = None

    clock.advance(1.0)
    backend.update("Enquanto fechado")
    assert first_mapping_ref.closed is True
    assert backend.health().status == BackendStatus.DISCONNECTED

    # Usuário reabre o RTSS (nova seção em memória) após o backoff de 1s
    buf_second = _make_rtss_buffer(osd_arr_size=4, osd_frame=100)
    active_mapping = FakeSharedMemoryMapping(buf_second)

    clock.advance(1.0)
    backend.update("Sessão 2")
    assert backend.health().status == BackendStatus.OK
    header_second = parse_header(buf_second)
    assert header_second.dwOSDFrame == 101
    assert read_slot_text(buf_second, header_second, 1) == "Sessão 2"

    backend.release()


def test_backend_reports_error_when_all_slots_are_occupied_without_crashing() -> None:
    buf = _make_rtss_buffer(osd_arr_size=2)
    _seed_slot(buf, 1, owner="OutroApp", text="Ocupado")
    backend = RtssOsdBackend(mapping_opener=lambda: FakeSharedMemoryMapping(buf))

    backend.open()
    assert backend.health().status == BackendStatus.OK

    backend.update("Texto bloqueado")
    assert backend.health().status == BackendStatus.ERROR
    assert "Nenhum slot OSD livre" in backend.health().message
    backend.release()


# ---------------------------------------------------------------------------
# Testes da camada Win32 (open_win32_rtss_mapping) com mock de kernel32 64-bit
# ---------------------------------------------------------------------------


class FakeKernel32:
    """Simula kernel32 Win32 API sobre um bloco real de memória ctypes 64-bit."""

    def __init__(self, backing_bytes: bytearray | None, *, fail_second_map: bool = False) -> None:
        self._raw_ctypes = (
            (ctypes.c_ubyte * len(backing_bytes)).from_buffer(backing_bytes)
            if backing_bytes is not None
            else None
        )
        self.fail_second_map = fail_second_map
        self.handle_value = 0x00000000_00ABCDEF
        self.open_calls = 0
        self.map_calls: list[int] = []
        self.unmap_calls: list[int] = []
        self.close_calls: list[int] = []

    def OpenFileMappingW(
        self,
        dwDesiredAccess: int,
        bInheritHandle: bool,
        lpName: str,
    ) -> int | None:
        self.open_calls += 1
        if self._raw_ctypes is None:
            return None
        return self.handle_value

    def MapViewOfFile(
        self,
        hFileMappingObject: int,
        dwDesiredAccess: int,
        dwFileOffsetHigh: int,
        dwFileOffsetLow: int,
        dwNumberOfBytesToMap: int,
    ) -> int | None:
        assert hFileMappingObject == self.handle_value
        self.map_calls.append(dwNumberOfBytesToMap)
        if len(self.map_calls) == 2 and self.fail_second_map:
            return None
        assert self._raw_ctypes is not None
        return ctypes.addressof(self._raw_ctypes)

    def UnmapViewOfFile(self, lpBaseAddress: int) -> int:
        self.unmap_calls.append(lpBaseAddress)
        return 1

    def CloseHandle(self, hObject: int) -> int:
        self.close_calls.append(hObject)
        return 1


def test_win32_mapping_two_stage_open_write_and_close() -> None:
    backing = _make_rtss_buffer(osd_arr_size=3, osd_frame=0)
    k32 = FakeKernel32(backing)

    mapping = open_win32_rtss_mapping("RTSSSharedMemoryV2", kernel32=k32)
    assert mapping is not None
    # Etapa 1 mapeia apenas HEADER_SIZE; etapa 2 mapeia o tamanho completo calculado do header
    assert k32.map_calls == [HEADER_SIZE, len(backing)]
    assert len(k32.unmap_calls) == 1
    assert k32.close_calls == []

    slot_idx = write_osd_slot(mapping.buffer, "Win32 64-bit OK", owner="HwPanel")
    assert slot_idx == 1
    assert read_slot_text(backing, parse_header(backing), 1) == "Win32 64-bit OK"

    mapping.close()
    mapping.close()  # idempotente
    assert len(k32.unmap_calls) == 2
    assert k32.close_calls == [k32.handle_value]


def test_win32_mapping_returns_none_when_rtss_closed_or_dead_and_cleans_handles() -> None:
    k32_closed = FakeKernel32(None)
    assert open_win32_rtss_mapping(kernel32=k32_closed) is None
    assert k32_closed.close_calls == []

    dead_backing = _make_rtss_buffer(signature=RTSS_SIGNATURE_DEAD)
    k32_dead = FakeKernel32(dead_backing)
    assert open_win32_rtss_mapping(kernel32=k32_dead) is None
    assert len(k32_dead.unmap_calls) == 1
    assert k32_dead.close_calls == [k32_dead.handle_value]

    valid_backing = _make_rtss_buffer()
    k32_fail2 = FakeKernel32(valid_backing, fail_second_map=True)
    with pytest.raises(Exception, match="MapViewOfFile"):
        open_win32_rtss_mapping(kernel32=k32_fail2)
    assert k32_fail2.close_calls == [k32_fail2.handle_value]


# ---------------------------------------------------------------------------
# Testes básicos da CLI tools/osd_test.py
# ---------------------------------------------------------------------------


def test_cli_osd_test_runs_and_releases_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    buf = _make_rtss_buffer(osd_arr_size=4, osd_frame=0)

    def _fake_backend_factory(*, owner: str = "HwPanel") -> RtssOsdBackend:
        return RtssOsdBackend(
            owner=owner,
            mapping_opener=lambda: FakeSharedMemoryMapping(buf),
        )

    monkeypatch.setattr(osd_test, "RtssOsdBackend", _fake_backend_factory)
    rc = osd_test.main(["CPU 55C | GPU 62C", "--duration", "0", "--interval", "0.05"])
    assert rc == 0
    # 1 incremento no update() + 1 incremento na limpeza do release() = 2
    header = parse_header(buf)
    assert header.dwOSDFrame == 2
    assert read_slot_owner(buf, header, 1) == ""
