"""Access-aware delivery of generated files."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
import json
import logging

from nicegui import ui

from nicegui_app.access_context import AccessMode, Capability
from nicegui_app.observability import new_request_reference
from nicegui_app.runtime import current_page_context
from nicegui_app.services.guest_downloads import (
    GuestDownloadCapacityError,
    guest_download_registry,
)
from nicegui_app.ui.i18n import t


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GeneratedFile:
    """One generated file with explicit delivery metadata."""

    filename: str
    media_type: str
    content: bytes
    access_mode: AccessMode
    cache_policy: str = "no-store"
    support_reference: str = ""


@dataclass(frozen=True)
class DownloadFailureTarget:
    """One generation of an already-mounted, sheet-owned status label."""

    element_id: str
    generation: str
    options_revision: str | None = None


def single_use_download_script(
    url: str,
    filename: str,
    failure_message: str,
    *,
    expected_media_type: str,
    failure_target: DownloadFailureTarget | None = None,
) -> str:
    """Fetch one authenticated file, validate it, and surface delivery errors."""

    target = None if failure_target is None else {
        "id": failure_target.element_id, "generation": failure_target.generation,
        "optionsRevision": failure_target.options_revision,
    }
    return (
        "(async() => {"
        "let objectUrl='',unavailable=false;"
        f"const feedbackTarget={json.dumps(target)};"
        "const activeTarget=()=>{const node=feedbackTarget?document.getElementById(feedbackTarget.id):null;"
        "return node?.closest('dialog')?.open&&node.dataset.exportGeneration===feedbackTarget.generation"
        "&&(feedbackTarget.optionsRevision===null||(node.dataset.exportOptionsRevision||'0')===feedbackTarget.optionsRevision)?node:null;};"
        "try {"
        "if(feedbackTarget&&!activeTarget())return;"
        f"const expectedType=String({json.dumps(expected_media_type)}).split(';',1)[0].trim().toLowerCase();"
        f"const response=await fetch({json.dumps(url)},{{credentials:'same-origin',cache:'no-store',headers:{{'Accept':expectedType}}}});"
        "const responseReference=response.headers.get('X-Request-ID')||'';"
        "if(!response.ok){unavailable=response.status===410;let detail={};try{detail=await response.json();}catch{};"
        "const reference=detail.reference||responseReference;"
        "throw new Error(reference?`REFERENCE:${reference}`:`HTTP:${response.status}`);}"
        "const actualType=String(response.headers.get('Content-Type')||'').split(';',1)[0].trim().toLowerCase();"
        "if(!expectedType||actualType!==expectedType)throw new Error(responseReference?`REFERENCE:${responseReference}`:'MEDIA_TYPE');"
        "const blob=await response.blob();"
        "if(!blob.size)throw new Error('EMPTY');"
        "if(feedbackTarget&&!activeTarget())return;"
        "objectUrl=URL.createObjectURL(blob);"
        "const anchor=document.createElement('a');"
        "anchor.href=objectUrl;"
        f"anchor.download={json.dumps(filename)};"
        "anchor.rel='noopener';anchor.style.display='none';"
        "document.body.appendChild(anchor);anchor.click();anchor.remove();"
        "document.body.dataset.syDownload='completed';"
        "}catch(error){"
        "const feedbackNode=activeTarget();"
        "if(feedbackTarget&&!feedbackNode)return;"
        "document.body.dataset.syDownload='failed';"
        "const reference=String(error?.message||'').startsWith('REFERENCE:')?String(error.message).slice(10):'';"
        f"const base={json.dumps(failure_message)};"
        "const label=document.documentElement.lang.startsWith('en')?'Support reference':'支援編號';"
        "if(feedbackTarget){"
        "feedbackNode.setAttribute('role','alert');feedbackNode.setAttribute('aria-live','assertive');"
        "feedbackNode.setAttribute('aria-busy','false');feedbackNode.textContent=base;"
        "if(reference){"
        "const more=document.createElement('details'),summary=document.createElement('summary');"
        "more.className='sy-download-reference';summary.textContent=label;"
        "more.append(summary,reference);feedbackNode.append(more);}"
        "feedbackNode.scrollIntoView({block:'nearest'});"
        "if(unavailable)feedbackNode.dispatchEvent(new CustomEvent('download-unavailable',{detail:feedbackTarget.generation}));}"
        "else if(window.Quasar?.Notify?.create){"
        "const actions=[{icon:'close',color:'white'}];"
        "if(reference)actions.unshift({label,color:'white',handler:()=>window.Quasar.Notify.create({"
        "message:label+' · '+reference,timeout:0,actions:[{icon:'close'}]})});"
        "window.Quasar.Notify.create({type:'negative',message:base,timeout:7000,actions});}"
        "else{window.alert(reference?base+'\\n'+label+' · '+reference:base);}"
        "}finally{if(objectUrl)window.setTimeout(()=>URL.revokeObjectURL(objectUrl),1000);}"
        "})();"
    )


def deliver_generated_download(
    content: bytes,
    filename: str,
    *,
    media_type: str = "application/octet-stream",
    feedback: Callable[..., None] | None = None,
    failure_target: DownloadFailureTarget | None = None,
) -> bool:
    """Queue one generated download and report whether delivery could start."""

    context = current_page_context()
    capability = (
        Capability.DEMO_RESULT_DOWNLOAD
        if context.principal.mode is AccessMode.GUEST
        else Capability.REAL_EXPORT
    )
    context.require(capability)
    session_id = context.principal.session_id
    if session_id and context.principal.mode in {AccessMode.GUEST, AccessMode.ADMIN}:
        generated = GeneratedFile(
            filename=filename,
            media_type=media_type,
            content=content,
            access_mode=context.principal.mode,
        )
        try:
            ticket = guest_download_registry().issue(
                access_mode=generated.access_mode,
                session_id=session_id,
                filename=generated.filename,
                content=generated.content,
                media_type=generated.media_type,
            )
        except GuestDownloadCapacityError:
            reference = context.request_reference.strip()
            if not reference.startswith("REQ-"):
                reference = new_request_reference()
            logger.warning(
                "Generated download admission rejected reference=%s mode=%s media_type=%s",
                reference,
                generated.access_mode.value,
                generated.media_type,
            )
            (feedback or ui.notify)(t("download_delivery_failed") + "\n" + t("support_reference_only", reference=reference), type="warning")
            return False
        ui.run_javascript(
            single_use_download_script(
                f"/api/generated-download/{ticket.token}",
                generated.filename,
                t("download_delivery_failed"),
                expected_media_type=generated.media_type,
                failure_target=failure_target,
            )
        )
        return True
    ui.download(content, filename, media_type=media_type)
    return True


__all__ = ["DownloadFailureTarget", "GeneratedFile", "deliver_generated_download", "single_use_download_script"]
