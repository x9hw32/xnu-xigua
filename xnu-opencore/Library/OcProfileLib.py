"""What a dump says about the phone, as one profile: who it is, its chip, its memory and screen, how it boots, and
what a HakiOS EFI for it still lacks. Every value says where it came from."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import OcAvbLib as avb, OcBootImageLib as bootimg, OcDeviceTreeLib as fdt, OcSocLib as socs

DEVICES = json.loads((Path(__file__).resolve().parents[1] / 'Include/Devices.json').read_text())
APPLE = {'name': 'iPhone 11', 'model': 'iPhone12,1', 'system': 'iOS'}
BUILDS = {'24B119': '27.2', '23G90': '26.6.2'}
SPLASH_LABELS = ('cont_splash_region', 'splash_region', 'cont_splash_mem', 'disp_rdump_region', 'display reserved',
                 'framebuffer', 'mtkfb', 'fb_reserve')      # (the last three: MediaTek's trees)


def slug(text: str) -> str:
    return re.sub(r'[^a-z0-9-]+', '-', (text or '').lower()).strip('-')


def known(name: str) -> dict:
    entry = DEVICES.get(name, {})
    return entry if isinstance(entry, dict) else {}


def number(value):
    return int(value, 0) if isinstance(value, str) else value


# --- the tree --------------------------------------------------------------------------------
def regs_by_path(root: fdt.Node) -> dict[str, list[tuple[int, int]]]:
    """reg of every node, read with its parent's #address-cells and #size-cells."""
    out = {}

    def visit(node, path, cells):
        for child in node.children:
            here = f'{path}/{child.name}' if path != '/' else f'/{child.name}'
            if 'reg' in child.props:
                out[here] = child.regs(*cells)
            own = (child.cell('#address-cells', 2), child.cell('#size-cells', 1))
            visit(child, here, own)
    visit(root, '/', (root.cell('#address-cells', 2), root.cell('#size-cells', 1)))
    return out


def splash(root: fdt.Node, regs) -> tuple[int, int] | None:
    reserved = root.find('/reserved-memory')
    if reserved is None:
        return None
    for child in reserved.children:
        words = (child.name + ' ' + child.string('label')).lower()
        if any(label in words for label in SPLASH_LABELS):
            found = regs.get(f'/reserved-memory/{child.name}')
            if found:
                return found[0]
    return None


def cpus(root: fdt.Node) -> dict:
    node = root.find('/cpus')
    if node is None:
        return {}
    cores = [c for c in node.children if c.string('device_type') == 'cpu' or c.name.startswith('cpu@')]
    if not cores:
        return {}
    # in the order of their MPIDR, which is the cores' numbering (/proc/device-tree gives them in any order)
    cores.sort(key=lambda c: c.cells('reg') or [0])
    capacities = [c.cell('capacity-dmips-mhz', 0) for c in cores]
    lowest = min(capacities) if any(capacities) else 0
    small = sum(1 << i for i, cap in enumerate(capacities) if cap and cap == lowest and cap != max(capacities))
    ids = [c.cells('reg')[-1] if c.cells('reg') else 0 for c in cores]
    shift = 8 if any(i & 0xff00 for i in ids) and not any(i & 0xff for i in ids) else 0
    out = {'cores': len(cores), 'core_shift': shift}
    if small:
        out['small_cores'] = small
    # (the psci node is at the top in Linux's trees and under /soc or elsewhere in some vendors')
    method = next((n.string('method') for _, n in root.walk() if n.name.split('@')[0] == 'psci' and n.string('method')), '')
    if method:
        out['psci'] = method
    return out


def first_compatible(root: fdt.Node, regs, patterns) -> tuple[str, list] | None:
    """The first node switched on whose compatible matches, else the first at all (a tree may leave the block off
    that the bootloader turns on, and its address is the same)."""
    hits = [(path, node) for path, node in root.walk() if path in regs and
            any(any(re.fullmatch(p, c) for p in patterns) for c in node.compatible())]
    for path, node in sorted(hits, key=lambda hit: not hit[1].enabled()):
        return path, regs[path]
    return None


def reserved(root: fdt.Node, regs) -> list[tuple[str, int, int]]:
    """The reserved-memory carve-outs Android's tree has: (label or name, base, size)."""
    out = []
    node = root.find('/reserved-memory')
    for child in node.children if node else []:
        for base, size in regs.get(f'/reserved-memory/{child.name}', [])[:1]:
            if size:
                out.append((child.string('label') or child.name.split('@', 1)[0], base, size))
    return sorted(out, key=lambda r: r[1])


# --- the profile -----------------------------------------------------------------------------
class ProfileError(ValueError):
    """The folder is not a dump OpenCore can read."""


def profile(dump: Path) -> dict:
    try:
        props = json.loads((dump / 'props.json').read_text())
    except FileNotFoundError:
        raise ProfileError(f'{dump}: not a dump (no props.json); opencore dump makes one') from None
    except ValueError as error:
        raise ProfileError(f'{dump / "props.json"}: not readable JSON ({error})') from None
    try:
        manifest = json.loads((dump / 'manifest.json').read_text()) if (dump / 'manifest.json').is_file() else {}
    except ValueError:
        manifest = {}
    try:
        root = fdt.parse_dtb((dump / 'dtb/android.dtb').read_bytes()) if (dump / 'dtb/android.dtb').is_file() else None
    except fdt.TreeError:
        root = None                         # (a damaged tree: read as none, and the report asks for a dump again)
    regs = regs_by_path(root) if root else {}
    compatible = root.compatible() if root else []
    msm = root.cell('qcom,msm-id') if root else None
    name = slug(props.get('ro.product.vendor.device') or props.get('ro.product.device', ''))
    soc, soc_from = socs.identify(props, compatible, msm)
    p = {
        'codename': name,
        'maker': props.get('ro.product.manufacturer', ''),
        'model': props.get('ro.product.model', ''),
        'marketname': props.get('ro.product.marketname', '') or props.get('ro.product.vendor.marketname', ''),
        'android': props.get('ro.build.version.release', ''),
        'first_api': int(props.get('ro.product.first_api_level', '0') or 0),
        'fingerprint': props.get('ro.build.fingerprint', ''),
        'qualcomm': socs.is_qualcomm(props, compatible),
        'vendor': socs.vendor(props, compatible),
        'soc': soc, 'soc_from': soc_from, 'soc_name': socs.NAMES.get(soc or '', ''),
        'msm_id': msm,
        'root_dump': bool(manifest.get('root')),
        'boot': {'slot': props.get('ro.boot.slot_suffix', ''), 'ab': props.get('ro.build.ab_update') == 'true',
                 'unlocked': {'0': True, '1': False}.get(props.get('ro.boot.flash.locked', '')),
                 'verified_boot': props.get('ro.boot.verifiedbootstate', ''),
                 'dynamic_partitions': props.get('ro.boot.dynamic_partitions') == 'true'},
        'display': {}, 'memory': {}, 'cpus': cpus(root) if root else {}, 'blocks': {}, 'files': {},
    }
    # What the bootloader itself told the kernel (/chosen/bootargs, set by ABL) outweighs Android's properties, which
    # ROMs and root modules rewrite to pass integrity checks: orange means unlocked, whatever getprop says.
    chosen = (root.child('chosen') or fdt.Node()).string('bootargs') if root else ''
    state = re.search(r'androidboot\.verifiedbootstate=(\w+)', chosen)
    device_state = re.search(r'androidboot\.vbmeta\.device_state=(\w+)', chosen)
    if device_state or state:
        unlocked = (device_state.group(1) == 'unlocked') if device_state else state.group(1) == 'orange'
        if unlocked != p['boot']['unlocked']:
            p['boot']['android_says'] = {True: 'unlocked', False: 'locked', None: 'nothing'}[p['boot']['unlocked']]
        p['boot']['unlocked'] = unlocked
        p['boot']['unlocked_from'] = 'the bootloader (/chosen/bootargs)'
        if state:
            p['boot']['verified_boot'] = state.group(1)
    header = dump / 'boot/header.bin'
    # the os_version a boot image is to carry: the phone's own boot image's, else its Android and security patch
    p['boot']['os_version'] = bootimg.os_version_of(props.get('ro.build.version.release', ''),
                                                    props.get('ro.build.version.security_patch', ''))
    # the AVB footer a boot image is to carry: the phone's own boot image's properties (a Pixel's bootloader reads the
    # OS version there), else none
    # (DUMP/boot/boot.img: the stock boot image, put there by hand, for a dump made without root)
    stock = dump / 'boot/boot.img'
    if (dump / 'boot/avb.json').is_file():
        p['boot']['avb'] = json.loads((dump / 'boot/avb.json').read_text())
    elif stock.is_file():
        try:
            p['boot']['avb'] = avb.read_footer(stock.read_bytes())
        except avb.AvbError:
            pass
    if not header.is_file() and stock.is_file():
        header = stock
    if header.is_file():
        p['boot']['header_version'] = bootimg.header_version(header.read_bytes())
        p['boot']['page'] = bootimg.stock_page(header.read_bytes())
        p['boot']['os_version'] = bootimg.stock_os_version(header.read_bytes()) or p['boot']['os_version']
    if (dump / 'display.json').is_file():
        p['display'].update(json.loads((dump / 'display.json').read_text()))
    if root:
        found = splash(root, regs)
        if found:
            p['display']['framebuffer'] = found[0]
            p['display']['framebuffer_size'] = found[1]
            p['display']['framebuffer_from'] = 'the device tree\'s splash region'
        for key, patterns in (('gic', [r'arm,gic-v3']), ('ufs', [r'qcom,ufshc', r'qcom,.*-ufshc']),
                              ('dsi0', [r'qcom,dsi-ctrl-hw-v.*', r'qcom,mdss-dsi-ctrl.*'])):
            hit = first_compatible(root, regs, patterns)
            if hit:
                p['blocks'][key] = [r[0] for r in hit[1][:2]]
        p['model_tree'] = root.string('model')
        soc_node = root.find('/soc')
        spans = [(a, s) for path, rs in regs.items() if path.startswith('/soc/') and path.count('/') == 2
                 for a, s in rs if 0 < a < 0x40000000 and s]
        if spans:
            lo = min(a for a, _ in spans) & ~0xFFFFF
            hi = (max(a + s for a, s in spans) + 0xFFFFF) & ~0xFFFFF
            p['io_span'] = [max(lo, 0x100000), min(hi, 0x40000000)]
        del soc_node
    cmdline = (dump / 'proc/cmdline').read_text() if (dump / 'proc/cmdline').is_file() else ''
    match = re.search(r'msm_drm\.dsi_display0=([^\s:]+)', cmdline)
    if match:
        p['display']['panel'] = match.group(1)
    meminfo = (dump / 'proc/meminfo').read_text() if (dump / 'proc/meminfo').is_file() else ''
    match = re.search(r'MemTotal:\s+(\d+) kB', meminfo)
    if match:
        p['memory']['total'] = int(match.group(1)) * 1024
    entry = known(name)
    if entry.get('framebuffer') and 'framebuffer' not in p['display']:
        p['display']['framebuffer'] = number(entry['framebuffer'])
        p['display']['framebuffer_from'] = 'Include/Devices.json'
    p['known'] = entry
    p['apple'] = entry.get('apple', APPLE)
    firmware = dump / 'firmware'
    p['files']['firmware'] = sum(1 for f in firmware.rglob('*') if f.is_file()) if firmware.is_dir() else 0
    p['files']['stock_dtb'] = (dump / 'dtb/stock.dtb').is_file()
    # where HakiOS's loader looks for its payload: free RAM on the phone? (the tree's reserved regions)
    p['payload_free'] = None
    if root:
        rsv = reserved(root, regs)
        p['payload_free'] = not any(b < 0xF4000000 and b + s > 0xF0000000 for _, b, s in rsv)
    p['files']['stock_lk'] = sorted(f.name for f in (dump / 'bootloader').glob('*.img')) if (dump / 'bootloader').is_dir() else []
    return p


def checklist(p: dict, efi: Path | None = None) -> list[tuple[str, str, str]]:
    """(state, what, how): ok, MISSING (no boot without it), NOTE (it boots, with less)."""
    rows = []

    def add(ok, what, how, hard=True):
        rows.append(('ok' if ok else 'MISSING' if hard else 'NOTE', what, '' if ok else how))
    vendor = p.get('vendor')
    add(vendor in socs.SUPPORTED, f'a chip HakiOS boots ({vendor or "unknown"})',
        'HakiOS\'s kernel has no MediaTek platform yet: its loader, drivers and boot path are Qualcomm\'s. This dump, the '
        'board draft and the firmware are the start of one' if vendor == socs.MEDIATEK else
        'HakiOS boots Qualcomm Snapdragon phones; MediaTek is dumped and drafted, other chips are not')
    add(bool(p['soc']), f'the chip is known ({p["soc"] or "?"})', p['soc_from'])
    if p['maker'].lower() == 'samsung':
        add(False, 'fastboot boot', 'Samsung\'s bootloader has no fastboot (Download mode, Odin): a boot image there is '
            'flashed into the boot partition, which OpenCore never does')
    add(p['boot']['unlocked'] is True, 'an unlocked bootloader',
        'Android reports it locked. Check in fastboot ("fastboot getvar unlocked"); unlocking is done with the '
        'maker\'s tool, erases the phone, and is your decision')
    add(bool(p['cpus']), 'the device tree', 'dump again with root (opencore dump --root)')
    add('framebuffer' in p['display'], 'the framebuffer\'s address (the loader knows the phone by it)',
        'the device tree had no splash region: dump with root, or read it from the loader\'s first line')
    if vendor == socs.MEDIATEK:
        add(bool(p['files'].get('stock_lk')), 'the stock bootloader (lk) read', 'dump with root (opencore dump --root)',
            hard=False)
    add(p['files'].get('stock_dtb'), 'the phone\'s own device trees, from its boot image (ABL needs them)',
        'dump with root (opencore dump --root); without them the live tree is sent, which ABL may refuse', hard=False)
    if (p['boot'].get('header_version') or 0) >= 3:
        add(bool(p['boot'].get('avb')), 'the stock boot image\'s AVB footer (a Pixel\'s bootloader reads the OS '
            'version from it)', 'dump with root, or copy the stock boot.img to DUMP/boot/boot.img', hard=False)
    add(p.get('payload_free') is not False, 'free RAM at 0xF0000000 for the payload (where the loader looks)',
        'the phone reserves it: HakiOS\'s loader must be built with another PAYLOAD_BASE')
    add(p['files']['firmware'] > 0, 'the phone\'s firmware (GPU, Wi-Fi, sound)', 'the dump has none', hard=False)
    if efi is not None:
        for path, what, how in (('BOOT/BOOTAA64.EFI', 'the loader', 'HakiOS: arch/arm64/boot/build.sh, or --loader FILE'),
                                ('OC/Kernel/kernel', 'the kernel', 'HakiOS: kernel/build.sh, or --kernel FILE'),
                                ('OC/UEFI/OpenDuet.bin', 'OpenDuet, the UEFI OpenCore boots it with',
                                 'opencore build makes it: brew install llvm lld / sudo apt install clang lld llvm'),
                                ('OC/UEFI/device-tree.dtb', 'the device tree for the boot image', 'opencore build writes it')):
            add((efi / path).is_file(), what, how)
    return rows
