"""
PDF parsing in a separate, short-lived process with a hard time limit.

pypdf holds the GIL during long operations, so a thread would still stall the event loop, and a stuck
parse can only be stopped by killing its process.
"""

import asyncio
import concurrent.futures
import multiprocessing

from ..pdftext import ImportError_, PdfContent, extract_pdf

# PDF parsing runs in separate processes: pypdf holds the GIL during long operations, so a thread would
# still stall the event loop, and a stuck parse can only be stopped by killing its process.
# Each import gets its own short-lived process, which exits when the PDF is done: no worker stays idle
# holding memory. The forkserver does not preload the server's __main__ (Daphne and Twisted), so the
# processes kept between imports are only Python's small multiprocessing helpers.
PDF_WORKERS = 2  # PDFs parsed at the same time
PDF_TIMEOUT = 30
_mp_context = multiprocessing.get_context("forkserver")
_mp_context.set_forkserver_preload([])
_pdf_slots: dict[int, asyncio.Semaphore] = {}


def _stop(executor: concurrent.futures.ProcessPoolExecutor, kill: bool) -> None:
    if kill:  # a hostile PDF is still being parsed
        for process in list(getattr(executor, "_processes", {}).values()):
            process.kill()
    executor.shutdown(wait=False, cancel_futures=True)


async def aextract_pdf(data: bytes) -> PdfContent:
    """Parse the PDF in a dedicated worker process with a hard time limit."""
    loop = asyncio.get_running_loop()
    slots = _pdf_slots.setdefault(id(loop), asyncio.Semaphore(PDF_WORKERS))
    async with slots:
        executor = concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=_mp_context)
        killed = False
        try:
            # ``extract_pdf`` lives in the lightweight ``pdftext`` module: the worker only imports pypdf.
            future = loop.run_in_executor(executor, extract_pdf, data)
            async with asyncio.timeout(PDF_TIMEOUT):
                return await future
        except TimeoutError:
            killed = True
            raise ImportError_("El PDF es demasiado complejo para importarlo.") from None
        except concurrent.futures.process.BrokenProcessPool:
            raise ImportError_("No se ha podido leer el PDF. ¿Está dañado?") from None
        finally:
            _stop(executor, kill=killed)
