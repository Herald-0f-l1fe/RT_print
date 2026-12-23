"""Send native document formats to the Botalka printer using IPP."""

from contextlib import closing
import http.client
import struct
import time


HOST = "192.168.1.221"
PATH = "/ipp/print"
URI = f"ipp://{HOST}{PATH}"
FORMATS = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
LAYOUT_MEDIA = {"a4": "iso_a4_210x297mm", "a5": "iso_a5_148x210mm"}

PRINT_JOB = 0x0002
VALIDATE_JOB = 0x0004
GET_JOBS = 0x000A
REQUEST_ID = 1


class PrinterRejected(Exception):
    """The printer returned an IPP error response."""


def _attribute(tag, name, value):
    name = name.encode("ascii")
    if isinstance(value, str):
        value = value.encode("utf-8")
    return struct.pack(">BH", tag, len(name)) + name + struct.pack(">H", len(value)) + value


def _payload(operation, attributes, job_attributes):
    standard = [
        (0x47, "attributes-charset", "utf-8"),
        (0x48, "attributes-natural-language", "en"),
        (0x45, "printer-uri", URI),
    ]
    payload = struct.pack(">BBHI", 1, 1, operation, REQUEST_ID) + b"\x01"
    payload += b"".join(_attribute(*attribute) for attribute in standard + attributes)
    if job_attributes:
        payload += b"\x02" + b"".join(_attribute(*attribute) for attribute in job_attributes)
    return payload + b"\x03"


def _body(payload, stream, size):
    deadline = time.monotonic() + 120
    yield payload
    remaining = size
    while remaining:
        if time.monotonic() >= deadline:
            raise TimeoutError("IPP upload deadline exceeded")
        chunk = stream.read(min(remaining, 64 * 1024))
        if not chunk:
            raise OSError("Document ended before the expected length")
        remaining -= len(chunk)
        yield chunk


def _response(data):
    if len(data) < 9:
        raise OSError("Incomplete IPP response")
    _, _, status, request_id = struct.unpack_from(">BBHI", data)
    if request_id != REQUEST_ID:
        raise OSError("Unexpected IPP request ID")
    if status >= 0x0400:
        raise PrinterRejected(f"Принтер отклонил запрос (IPP 0x{status:04x}).")
    if status >= 0x0100:
        raise OSError("Unexpected IPP status")

    groups = []
    pos = 8
    name = b""
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == 0x03:
            return groups
        if tag < 0x10:
            groups.append((tag, {}))
            name = b""
            continue

        try:
            name_size = struct.unpack_from(">H", data, pos)[0]
            pos += 2
            if name_size:
                name = data[pos:pos + name_size]
            pos += name_size
            value_size = struct.unpack_from(">H", data, pos)[0]
            pos += 2
        except struct.error as exc:
            raise OSError("Incomplete IPP attribute") from exc
        if pos + value_size > len(data) or not groups:
            raise OSError("Invalid IPP attribute")
        if tag in (0x21, 0x23) and value_size == 4:
            groups[-1][1][name] = struct.unpack_from(">i", data, pos)[0]
        pos += value_size
    raise OSError("Missing IPP end tag")


def _request(operation, attributes, job_attributes=(), stream=None, size=0):
    payload = _payload(operation, attributes, job_attributes)
    with closing(http.client.HTTPConnection(HOST, 631, timeout=8 if stream is not None else 2)) as connection:
        connection.request(
            "POST",
            PATH,
            body=payload if stream is None else _body(payload, stream, size),
            headers={"Content-Type": "application/ipp", "Content-Length": str(len(payload) + size)},
        )
        response = connection.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/ipp":
            raise OSError(f"Unexpected HTTP response from printer ({response.status})")
        return _response(response.read(65536))


def _job_options(title, mime_type, copies, sides, layout_media=None):
    operation = [
        (0x42, "job-name", title),
        (0x49, "document-format", mime_type),
        (0x22, "ipp-attribute-fidelity", b"\x01"),
    ]
    job = [(0x21, "copies", struct.pack(">i", copies)), (0x44, "sides", sides)]
    if layout_media:
        job.extend([
            (0x44, "media", LAYOUT_MEDIA[layout_media]),
            (0x44, "print-scaling", "none"),
            # The browser has already laid out and oriented every face.
            (0x23, "orientation-requested", struct.pack(">i", 7)),
        ])
    return operation, job


def validate_job(mime_type, copies, sides, layout_media=None):
    operation, job = _job_options("Botalka validation", mime_type, copies, sides, layout_media)
    _request(VALIDATE_JOB, operation, job)


def print_document(stream, size, title, mime_type, copies, sides, layout_media=None):
    operation, job = _job_options(title, mime_type, copies, sides, layout_media)
    groups = _request(PRINT_JOB, operation, job, stream, size)
    for group, values in groups:
        if group == 0x02 and values.get(b"job-id", 0) > 0:
            return values[b"job-id"]
    raise OSError("Printer did not return a job ID")


def active_jobs():
    groups = _request(GET_JOBS, [
        (0x44, "which-jobs", "not-completed"),
        (0x21, "limit", struct.pack(">i", 25)),
        (0x44, "requested-attributes", "job-id"),
        (0x44, "", "job-state"),
    ])
    states = {3: "в очереди", 4: "приостановлено", 5: "обрабатывается", 6: "остановлено"}
    return [
        f"Принтер · №{values[b'job-id']} · {states[values[b'job-state']]}"
        for group, values in groups
        if group == 0x02 and b"job-id" in values and values.get(b"job-state") in states
    ]
