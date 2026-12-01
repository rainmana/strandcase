"""Collect the source and notices for non-Go assets inside the Foundry executable."""

import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
from urllib.request import urlopen


PSL_MODULE = "golang.org/x/net"
PSL_REVISION = "d6c92f1bbb7433e5db7b8405c25d4035fb8ff376"
PSL_URL = f"https://raw.githubusercontent.com/publicsuffix/list/{PSL_REVISION}"
PSL_SOURCE_HASH = "a5638281157e8c902b127a5376f9ea2d024bf2ee11524133a6a76cd1d14ee7be"
MPL_HASH = "66a3107d5ad6a058aab753eaac2047ccb2ed0e39465dd0fe5844da3e300d5172"
PSL_GENERATED = {
    "gen.go": "c2d87418038d231f84b6ebaf03dac90ce76b7574ba4af45ff64de9b021917a4b",
    "table.go": "00add19ece14eec90b1320a81dc2c680474e88255e08df82f2d942bcf414979a",
    "data/children": "761402a681757153843a161c71955577e76a5ef96abc1a845d20a9a96304bfb7",
    "data/nodes": "47ed63d4f3763b7e4515345e1f06054d3bff97c6175a6f53466218e633a0b9cb",
    "data/text": "9b649c8a6aeabdb8971286d07683a20dc00e406a99631f960e0a47bb85df4af8",
}

UNISEG_MODULE = "github.com/rivo/uniseg"
UCD_LICENSE = "https://raw.githubusercontent.com/unicode-org/cldr/release-42/unicode-license.txt"
UCD_LICENSE_HASH = "e6795346adb86b0fcd0df1fdeadbdbbf5276520e85fdf3d268a1196b532131ba"
UCD_TABLES = {
    "eastasianwidth.go": "1cd2368ddedc56182d2f64576f2a713a2ad6234265d940575285f61006527c5b",
    "emojipresentation.go": "c4e1921aafedd787a29a0a6e329b85c6833eb1cfad0cfaf00450783f99e33b9c",
    "graphemeproperties.go": "321483625d9a4aa92e4a5730df51c59d5b49725cd20e3879749488e5628b3da8",
    "lineproperties.go": "d73432ab989195312fdaa4f4dcea34c7bfb478160b98ad26fbc31df94f898b45",
    "sentenceproperties.go": "272502600803b8e99721cb9d76002a6546ea2350056bf66bb7860c39a2032bd9",
    "wordproperties.go": "10136e6c3c8ea619276428d59278e312aa4ce33b2e50d98f3a618f162b3a5864",
}

FOUNDRY_MODULE = "github.com/helixdb/helix-foundry/backend"
LIBERATION_LICENSE = "https://raw.githubusercontent.com/liberationfonts/liberation-fonts/2.1.5/LICENSE"
LIBERATION_LICENSE_HASH = "93fed46019c38bbe566b479d22148e2e8a1e85ada614accb0211c37b2c61c19b"
SAMPLE_PDFS = {
    "Brightmoor Facilities order form.pdf": "08e3bba4c8f90b03df3a2171c51538de0174558c854627b357aea727ac89ac32",
    "Halvorsen Freight master agreement.pdf": "c47c6cb6a419f2165d2474dd9655c7c55b11c7102e5001353ed472a881018c9a",
    "Pinecrest Home Health order form.pdf": "0282c4d039c8c0373cdeff2282d60b0d1a103053eedadc1e750870ee3157c5e7",
}

PDF_MODULE = "github.com/klippa-app/go-pdfium"
PDF_BLOB = "internal/pdfium_wasm/pdfium.wasm"
PDF_BLOB_HASH = "e6f77e01dce34de05ad62515114152da580b64c23871e3e3e2afef3f7bb88ade"
PDF_WRAPPER_REVISION = "11bf9b414bfb91be1d502e7da6c01b8c0cdfb725"
PDF_UPDATE = f"https://github.com/klippa-app/go-pdfium/commit/{PDF_WRAPPER_REVISION}"
PDF_BLOB_URL = f"https://raw.githubusercontent.com/klippa-app/go-pdfium/{PDF_WRAPPER_REVISION}/{PDF_BLOB}"
PDF_REPORT_REVISION = "bda74975c2240b8034e1d596777465f08466a0c3"
PDF_REPORT_ROOT = f"https://raw.githubusercontent.com/klippa-app/go-pdfium/{PDF_REPORT_REVISION}"
PDF_REPORT = f"{PDF_REPORT_ROOT}/NATIVE_VS_WEBASSEMBLY.md"
PDF_REPORT_HASH = "da1a06e2315b01c67522cce32eea551abb14ef2cdee65526642ee66a3ea5f56f"
PATCH_REVISION = "e421f5c0ddb7bbc080e9b62c7f2504820e9f27b4"
PATCH_TREE = f"https://github.com/jerbob92/pdfium-binaries/tree/{PATCH_REVISION}"
PATCH_ARCHIVE = f"https://codeload.github.com/jerbob92/pdfium-binaries/tar.gz/{PATCH_REVISION}"
PATCH_ARCHIVE_HASH = "a9c759fe97e787921595214858a779733201a1cc29d6c79207559f384044041a"
CHROMIUM_DEPS = "https://raw.githubusercontent.com/chromium/chromium/158.0.8111.0/DEPS"
CHROMIUM_DEPS_HASH = "dc7c976525c44ee4b2131456b20a9d87e6cbf05cc90747515c60fd203ea33b86"
PDF_SOURCE_REVISION = "a50f1a5953264de698f398fe3a2ef6153677fafa"
PDF_ARCHIVE = "https://github.com/bblanchon/pdfium-binaries/releases/download/chromium%2F8111/pdfium-wasm.tgz"
PDF_ARCHIVE_HASH = "ed8ee2e70c628a4bd261fade8e381079aca250aeb5b1f3192c59682f8441fdcd"
STOCK_BLOB_HASH = "bf6edcba65565259103e2fd655faea698b2a0b28800de8b81fe09ebb21ff263d"
EMSCRIPTEN_URL = "https://raw.githubusercontent.com/emscripten-core/emscripten/6.0.13"
PDF_TOOLCHAIN = {
    "patches-LICENSE": (
        f"https://raw.githubusercontent.com/jerbob92/pdfium-binaries/{PATCH_REVISION}/LICENSE",
        "493abc10084b58f97dce3fac1654624e1a25788f17180fe8925786c266cd2416",
    ),
    "emscripten-LICENSE": (
        f"{EMSCRIPTEN_URL}/LICENSE",
        "620a78084fc7ca97c0b5dea9abf891f3ffcadfdbf305276f099c9c4e12fc1d86",
    ),
    "emscripten-AUTHORS": (
        f"{EMSCRIPTEN_URL}/AUTHORS",
        "b865d6074c7f13366cad82990ba58bbe0a3f3eccf5fa47e50aa02693de4e895e",
    ),
    "musl-COPYRIGHT": (
        f"{EMSCRIPTEN_URL}/system/lib/libc/musl/COPYRIGHT",
        "b870108ec5e7790e9f9919064f1b9421d62d5f9b0e6c230c6adf7ea2da62e97b",
    ),
    "libcxx-LICENSE.txt": (
        f"{EMSCRIPTEN_URL}/system/lib/libcxx/LICENSE.TXT",
        "539dd7aed86e8a4f12cbdd0e6c50c189c7d74847e4fecc64ce2c6ee3a01da38b",
    ),
    "libcxxabi-LICENSE.txt": (
        f"{EMSCRIPTEN_URL}/system/lib/libcxxabi/LICENSE.TXT",
        "e2b35be49f7284a45b7baca8fc7b3ab7440e7902392b2528a457816b5bb2a15c",
    ),
}


def verify(data: bytes, expected: str, source: str) -> bytes:
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise ValueError(f"Unexpected SHA-256 for {source}: {actual} (expected {expected})")
    return data


def download(url: str, digest: str) -> bytes:
    """An optional content-addressed cache supports repeatable, offline packaging."""
    cache_dir = os.environ.get("STRANDCASE_LICENSE_CACHE")
    cached = Path(cache_dir) / digest if cache_dir else None
    if cached and cached.is_file():
        return verify(cached.read_bytes(), digest, str(cached))
    with urlopen(url, timeout=45) as response:
        data = verify(response.read(4 * 1024 * 1024 + 1), digest, url)
    if cached:
        cached.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cached.parent, delete=False) as staged:
            staged.write(data)
        Path(staged.name).replace(cached)
    return data


def public_suffix(directory: Path) -> tuple[dict, dict[str, bytes]]:
    src = directory / "publicsuffix"
    files = {
        name: verify((src / name).read_bytes(), digest, str(src / name))
        for name, digest in PSL_GENERATED.items()
    }
    source_url = f"{PSL_URL}/public_suffix_list.dat"
    files.update({
        "public_suffix_list.dat": download(source_url, PSL_SOURCE_HASH),
        "LICENSE": verify(
            (Path(__file__).resolve().parents[2] / "docs/licenses/MPL-2.0.txt").read_bytes(),
            MPL_HASH, f"{PSL_URL}/LICENSE",
        ),
        "README.txt": (
            "Public Suffix List\n\n"
            f"Revision {PSL_REVISION}\n"
            "The included public_suffix_list.dat is the Source Code Form of the list under MPL-2.0.\n"
            "The accompanying gen.go, table.go and data/ files are from golang.org/x/net/publicsuffix.\n"
            f"Source: {source_url}\n"
        ).encode(),
    })
    return {
        "component": "Public Suffix List", "module": PSL_MODULE, "revision": PSL_REVISION,
        "source": source_url, "sourceSha256": PSL_SOURCE_HASH, "license": "MPL-2.0",
    }, files


def unicode_tables(directory: Path) -> tuple[dict, dict[str, bytes]]:
    for name, digest in UCD_TABLES.items():
        verify((directory / name).read_bytes(), digest, str(directory / name))
    return {
        "component": "Unicode Character Database", "version": "15.0.0", "module": UNISEG_MODULE,
        "tables": UCD_TABLES, "license": "Unicode-DFS-2016", "licenseSource": UCD_LICENSE,
    }, {"UNICODE-LICENSE.txt": download(UCD_LICENSE, UCD_LICENSE_HASH)}


def sample_fonts(directory: Path) -> tuple[dict, dict[str, bytes]]:
    samples = directory / "sample/acme"
    if {path.name for path in samples.glob("*.pdf")} != set(SAMPLE_PDFS):
        raise ValueError(f"Review embedded fonts in the changed set of PDF samples in {samples}")
    for name, digest in SAMPLE_PDFS.items():
        verify((samples / name).read_bytes(), digest, str(samples / name))
    return {
        "component": "Liberation Sans and Liberation Serif", "version": "2.1.5",
        "module": FOUNDRY_MODULE, "samplePDFs": SAMPLE_PDFS, "license": "OFL-1.1",
        "licenseSource": LIBERATION_LICENSE,
        "evidence": "The regular and bold TrueType subsets in each PDF identify version 2.1.5 in their name tables.",
    }, {"OFL.txt": download(LIBERATION_LICENSE, LIBERATION_LICENSE_HASH)}


def pdfium(directory: Path) -> tuple[dict, dict[str, bytes]]:
    verify((directory / PDF_BLOB).read_bytes(), PDF_BLOB_HASH, str(directory / PDF_BLOB))
    archive = download(PDF_ARCHIVE, PDF_ARCHIVE_HASH)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as contents:
        for entry in contents:
            path = Path(entry.name)
            if entry.isfile() and path.parent == Path("licenses"):
                files[f"stock-8111/{path.name}"] = contents.extractfile(entry).read()
        for name in ("LICENSE", "VERSION", "args.gn"):
            files[f"stock-build/{name}"] = contents.extractfile(name).read()
        verify(contents.extractfile("lib/pdfium.wasm").read(), STOCK_BLOB_HASH, PDF_ARCHIVE)
    for name, (url, digest) in PDF_TOOLCHAIN.items():
        files[f"build/{name}"] = download(url, digest)
    files["build/go-pdfium-maintainer-report.md"] = download(PDF_REPORT, PDF_REPORT_HASH)
    files["README.txt"] = (
        "PDFium 8111 in the Foundry executable\n\n"
        "This software is based in part on the work of the Independent JPEG Group.\n"
        "This software is based in part on the work of the FreeType Team.\n\n"
        f"Go module asset: {PDF_MODULE}/{PDF_BLOB}\n"
        f"SHA-256 of the embedded WASM: {PDF_BLOB_HASH}\n"
        f"Exact upstream WASM bytes: {PDF_BLOB_URL}\n"
        f"Upstream update identifying PDFium 8111: {PDF_UPDATE}\n\n"
        f"stock-8111 contains the component notices from {PDF_ARCHIVE}.\n"
        f"SHA-256 of that archive: {PDF_ARCHIVE_HASH}\n"
        f"SHA-256 of the stock WASM: {STOCK_BLOB_HASH}\n\n"
        "In build/go-pdfium-maintainer-report.md the maintainer identifies the\n"
        "chromium/8111 PDFium source and jerbob92's wasm-standalone patch branch.\n"
        "The WASM at the report revision has the same SHA-256 as the embedded file.\n"
        f"Maintainer report: {PDF_REPORT}\n"
        f"WASM at that revision: {PDF_REPORT_ROOT}/{PDF_BLOB}\n\n"
        "The stock notices and supplemental build licenses cover known components.\n"
        "The exact patch commit and complete list of linked objects remain unverified.\n"
        f"The last patch-tree revision before the binary update was {PATCH_TREE}.\n\n"
        f"Candidate patch archive: {PATCH_ARCHIVE}\n"
        f"SHA-256: {PATCH_ARCHIVE_HASH}\n"
        f"Chromium 158.0.8111.0 dependency manifest: {CHROMIUM_DEPS}\n"
        f"SHA-256: {CHROMIUM_DEPS_HASH}\n"
        f"Confirmed PDFium base revision: {PDF_SOURCE_REVISION}\n\n"
        "A compatibility check with go-pdfium v1.21.4 opened the Brightmoor sample with\n"
        "the embedded module and counted two pages. The stock WASM could not start a\n"
        "worker because its required emscripten_resize_heap host function was absent.\n"
        "The custom module also exports callback and JPEG functions absent from stock.\n"
    ).encode()
    return {
        "component": "PDFium WebAssembly", "module": PDF_MODULE, "version": "8111",
        "asset": PDF_BLOB, "assetSha256": PDF_BLOB_HASH, "assetUrl": PDF_BLOB_URL,
        "versionCommit": PDF_UPDATE,
        "maintainerReport": PDF_REPORT, "maintainerReportSha256": PDF_REPORT_HASH,
        "maintainerReportWasm": f"{PDF_REPORT_ROOT}/{PDF_BLOB}", "maintainerReportWasmSha256": PDF_BLOB_HASH,
        "pdfiumSourceRevision": PDF_SOURCE_REVISION, "patchBranch": "wasm-standalone",
        "stockNoticeArchive": PDF_ARCHIVE, "stockNoticeArchiveSha256": PDF_ARCHIVE_HASH,
        "stockWasmSha256": STOCK_BLOB_HASH, "patchTreeAtUpdate": PATCH_TREE,
        "candidatePatchArchive": PATCH_ARCHIVE, "candidatePatchArchiveSha256": PATCH_ARCHIVE_HASH,
        "chromiumDeps": CHROMIUM_DEPS, "chromiumDepsSha256": CHROMIUM_DEPS_HASH,
        "stockPdfiumSourceRevision": PDF_SOURCE_REVISION,
        "toolchainNoticeSources": {name: url for name, (url, _) in PDF_TOOLCHAIN.items()},
    }, files


def collect(output: Path, module_dirs: dict[str, Path]) -> tuple[list[dict], list[str]]:
    records = []
    reviews = []
    for module, name, reader in (
        (PSL_MODULE, "public-suffix-list", public_suffix),
        (PDF_MODULE, "pdfium", pdfium),
        (UNISEG_MODULE, "unicode-15", unicode_tables),
        (FOUNDRY_MODULE, "sample-pdf-fonts", sample_fonts),
    ):
        if module not in module_dirs:
            continue
        record, files = reader(module_dirs[module])
        record["files"] = []
        for filename, data in sorted(files.items()):
            relative = Path("supplements") / name / filename
            destination = output / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            record["files"].append({
                "path": relative.as_posix(), "sha256": hashlib.sha256(data).hexdigest(),
            })
        records.append(record)
        if module == PDF_MODULE:
            reviews.append(
                "For redistribution of the custom PDFium 8111 WASM, review whether the available "
                "notices and source provenance meet the distributor's requirements. The maintainer "
                "identifies the base revision and patch branch. The exact patch commit and complete "
                "list of linked objects remain unverified."
            )
    return records, reviews
