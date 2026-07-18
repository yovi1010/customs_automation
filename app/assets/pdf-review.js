(function () {
    "use strict";

    window.__pdfViewers = window.__pdfViewers || {};

    function previewMessages(pane) {
        return {
            loading: pane.getAttribute("data-pdf-message-loading") || "Loading source PDF…",
            notFound: pane.getAttribute("data-pdf-message-not-found") || "Source PDF was not found.",
            unauthorized:
                pane.getAttribute("data-pdf-message-unauthorized") ||
                "You are not authorized to view this source PDF.",
            corrupt:
                pane.getAttribute("data-pdf-message-corrupt") ||
                "The source PDF is corrupt or unsupported.",
            runtime:
                pane.getAttribute("data-pdf-message-runtime") ||
                "The PDF viewer could not start.",
            render:
                pane.getAttribute("data-pdf-message-render") ||
                "The source PDF could not be rendered.",
        };
    }

    function createViewer(fileId) {
        var fid = String(fileId);
        var pane = document.getElementById("verify-pdf-pane-" + fid);
        if (!pane) return null;
        if (String(pane.getAttribute("data-pdf-file-id") || "") !== fid) return null;

        var pdfUrl = pane.getAttribute("data-pdf-url") || "";
        var messages = previewMessages(pane);
        var currentPage = 1;
        var pdfDoc = null;
        var loadPromise = null;
        var rendering = false;
        var fitScale = 1;
        var zoomFactor = 1;
        var dpr = window.devicePixelRatio || 1;

        function setPreviewState(state, message) {
            var status = document.getElementById("pdf-preview-status-" + fid);
            var messageElement = document.getElementById("pdf-preview-message-" + fid);
            var retry = status && status.querySelector('[data-action="retry-pdf"]');
            var canvasInner = document.getElementById("pdf-canvas-inner-" + fid);
            if (!status) return;
            status.setAttribute("data-pdf-preview-state", state);
            status.hidden = state === "ready";
            if (messageElement && message) messageElement.textContent = message;
            if (retry) retry.hidden = state !== "error";
            if (canvasInner) canvasInner.hidden = state !== "ready";
        }

        function errorMessage(error) {
            var status = error && Number(error.status);
            var name = String((error && error.name) || "");
            if (status === 404) return messages.notFound;
            if (status === 401 || status === 403) return messages.unauthorized;
            if (name === "InvalidPDFException" || name === "FormatError") return messages.corrupt;
            if (name === "PdfJsRuntimeError" || name === "PdfIdentityError") return messages.runtime;
            return messages.render;
        }

        function viewerSize() {
            var wrapper = document.getElementById("pdf-canvas-wrapper-" + fid);
            var left = document.getElementById("verification-left");
            var width = wrapper && wrapper.clientWidth ? wrapper.clientWidth : 0;
            var height = wrapper && wrapper.clientHeight ? wrapper.clientHeight : 0;
            if (width < 240 && pane.clientWidth) width = Math.max(width, pane.clientWidth);
            if (width < 240 && left && left.clientWidth) width = Math.max(width, left.clientWidth);
            if (height < 240 && pane.clientHeight) height = Math.max(height, pane.clientHeight - 56);
            if (height < 240 && left && left.clientHeight) height = Math.max(height, left.clientHeight - 56);
            if (width < 240) width = 600;
            if (height < 240) height = 800;
            return {
                width: Math.max(width - 32, 240),
                height: Math.max(height - 32, 320),
            };
        }

        function updateZoomLabel() {
            var element = document.getElementById("pdf-zoom-level-" + fid);
            if (element) element.textContent = Math.round(zoomFactor * 100) + "%";
        }

        function renderPage(pageNumber) {
            if (!pdfDoc) return Promise.resolve();
            if (rendering) {
                return new Promise(function (resolve) {
                    window.setTimeout(function () {
                        resolve(renderPage(pageNumber));
                    }, 40);
                });
            }
            var page = Number.isFinite(pageNumber) ? pageNumber : 1;
            page = Math.max(1, Math.min(page, pdfDoc.numPages || page));
            currentPage = page;
            rendering = true;
            return pdfDoc
                .getPage(page)
                .then(function (pdfPage) {
                    var canvas = document.getElementById("pdf-canvas-" + fid);
                    if (!canvas) throw new Error(messages.render);
                    var context = canvas.getContext("2d");
                    var viewport = pdfPage.getViewport({ scale: fitScale * zoomFactor * dpr });
                    canvas.width = viewport.width;
                    canvas.height = viewport.height;
                    canvas.style.width = Math.round(viewport.width / dpr) + "px";
                    canvas.style.height = Math.round(viewport.height / dpr) + "px";
                    return pdfPage.render({ canvasContext: context, viewport: viewport }).promise;
                })
                .then(function () {
                    rendering = false;
                    var input = document.getElementById("pdf-page-input-" + fid);
                    if (input) {
                        input.value = String(page);
                        input.max = String(pdfDoc.numPages);
                    }
                    updateZoomLabel();
                    setPreviewState("ready");
                    var startedAt = Number(pane.getAttribute("data-pdf-preview-started-at") || "0");
                    if (startedAt > 0 && window.performance && window.performance.now) {
                        pane.setAttribute(
                            "data-pdf-preview-duration-ms",
                            String(Math.round(window.performance.now() - startedAt)),
                        );
                        pane.removeAttribute("data-pdf-preview-started-at");
                    }
                    if (window.syncBatchDetectedSegmentForPage) {
                        window.syncBatchDetectedSegmentForPage(Number(fid), page);
                    }
                })
                .catch(function (error) {
                    rendering = false;
                    setPreviewState("error", errorMessage(error));
                });
        }

        function resizeToContainer(renderAfter) {
            if (!pdfDoc) return Promise.resolve();
            return pdfDoc
                .getPage(currentPage)
                .then(function (page) {
                    var natural = page.getViewport({ scale: 1 });
                    fitScale = Math.max(viewerSize().width / natural.width, 0.1);
                    if (renderAfter) return renderPage(currentPage);
                    return null;
                })
                .catch(function (error) {
                    setPreviewState("error", errorMessage(error));
                });
        }

        function ensurePdfLoaded() {
            if (pdfDoc) return Promise.resolve(pdfDoc);
            if (loadPromise) return loadPromise;
            setPreviewState("loading", messages.loading);
            if (!pdfUrl || pane.getAttribute("data-pdf-url") !== pdfUrl) {
                var identityError = new Error(messages.runtime);
                identityError.name = "PdfIdentityError";
                setPreviewState("error", messages.runtime);
                return Promise.reject(identityError);
            }
            if (typeof window.pdfjsLib === "undefined") {
                var runtimeError = new Error(messages.runtime);
                runtimeError.name = "PdfJsRuntimeError";
                setPreviewState("error", messages.runtime);
                return Promise.reject(runtimeError);
            }
            pane.setAttribute(
                "data-pdf-preview-started-at",
                String(window.performance && window.performance.now ? window.performance.now() : Date.now()),
            );
            window.pdfjsLib.GlobalWorkerOptions.workerSrc =
                "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
            loadPromise = window.pdfjsLib
                .getDocument({ url: pdfUrl, withCredentials: true })
                .promise.then(function (documentHandle) {
                    pdfDoc = documentHandle;
                    var count = document.getElementById("pdf-page-count-" + fid);
                    if (count) count.textContent = String(documentHandle.numPages);
                    return documentHandle;
                })
                .catch(function (error) {
                    loadPromise = null;
                    setPreviewState("error", errorMessage(error));
                    throw error;
                });
            return loadPromise;
        }

        function initViewer() {
            return ensurePdfLoaded()
                .then(function () {
                    return resizeToContainer(false);
                })
                .then(function () {
                    return renderPage(currentPage);
                })
                .catch(function (error) {
                    setPreviewState("error", errorMessage(error));
                    return null;
                });
        }

        function retryViewer() {
            var destroyResult =
                pdfDoc && typeof pdfDoc.destroy === "function" ? pdfDoc.destroy() : Promise.resolve();
            pdfDoc = null;
            loadPromise = null;
            rendering = false;
            return Promise.resolve(destroyResult).then(initViewer, initViewer);
        }

        return {
            activate: function () {
                window.requestAnimationFrame(function () {
                    initViewer();
                });
            },
            init: initViewer,
            retry: retryViewer,
            resizeToContainer: function (renderAfter) {
                return resizeToContainer(Boolean(renderAfter));
            },
            zoomIn: function () {
                zoomFactor = Math.min(Number((zoomFactor + 0.1).toFixed(2)), 5);
                updateZoomLabel();
                resizeToContainer(true);
            },
            zoomOut: function () {
                zoomFactor = Math.max(Number((zoomFactor - 0.1).toFixed(2)), 0.1);
                updateZoomLabel();
                resizeToContainer(true);
            },
            prevPage: function () {
                if (currentPage > 1) renderPage(currentPage - 1);
            },
            nextPage: function () {
                if (pdfDoc && currentPage < pdfDoc.numPages) renderPage(currentPage + 1);
            },
            jumpToPage: function (pageNumber) {
                var target = parseInt(pageNumber, 10);
                if (!Number.isFinite(target) || target < 1) return;
                currentPage = pdfDoc ? Math.min(target, pdfDoc.numPages) : target;
                if (pdfDoc) renderPage(currentPage);
                else initViewer();
            },
            ownsPane: function (candidate) {
                return candidate === pane;
            },
        };
    }

    window.ensureBatchPdfViewer = function (fileId) {
        var fid = String(fileId);
        var current = window.__pdfViewers[fid];
        var pane = document.getElementById("verify-pdf-pane-" + fid);
        if (current && pane && current.ownsPane && current.ownsPane(pane)) return current;
        var viewer = createViewer(fid);
        if (viewer) window.__pdfViewers[fid] = viewer;
        return viewer;
    };

    function activateFile(fileId) {
        var viewer = window.ensureBatchPdfViewer(fileId);
        if (viewer && typeof viewer.activate === "function") viewer.activate();
    }

    document.addEventListener("batch:pdf-activate", function (event) {
        var detail = event && event.detail ? event.detail : {};
        if (detail.fileId !== undefined && detail.fileId !== null) activateFile(detail.fileId);
    });

    document.addEventListener("htmx:afterSettle", function () {
        var pane = document.querySelector('.verify-pdf-pane.is-active[aria-hidden="false"]');
        if (pane) activateFile(pane.getAttribute("data-pdf-file-id"));
    });

    function activateVisiblePane() {
        var pane = document.querySelector('.verify-pdf-pane.is-active[aria-hidden="false"]');
        if (pane) activateFile(pane.getAttribute("data-pdf-file-id"));
    }

    function observeReviewPanels() {
        if (!document.body || window.__batchPdfMutationObserver) return;
        window.__batchPdfMutationObserver = new MutationObserver(function (mutations) {
            var addedReviewContent = mutations.some(function (mutation) {
                return Array.prototype.some.call(mutation.addedNodes || [], function (node) {
                    return (
                        node.nodeType === 1 &&
                        (node.matches('.verify-pdf-pane, .batch-verify-fragment') ||
                            node.querySelector('.verify-pdf-pane'))
                    );
                });
            });
            if (addedReviewContent) window.requestAnimationFrame(activateVisiblePane);
        });
        window.__batchPdfMutationObserver.observe(document.body, { childList: true, subtree: true });
        activateVisiblePane();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", observeReviewPanels, { once: true });
    } else {
        observeReviewPanels();
    }

    document.addEventListener("click", function (event) {
        var button = event.target.closest(
            '[data-action="zoom-in"],[data-action="zoom-out"],[data-action="prev-page"],' +
                '[data-action="next-page"],[data-action="jump-page"],[data-action="retry-pdf"]',
        );
        if (!button) return;
        var viewer = window.ensureBatchPdfViewer(button.getAttribute("data-file-id"));
        if (!viewer) return;
        var action = button.getAttribute("data-action");
        if (action === "zoom-in") viewer.zoomIn();
        else if (action === "zoom-out") viewer.zoomOut();
        else if (action === "prev-page") viewer.prevPage();
        else if (action === "next-page") viewer.nextPage();
        else if (action === "jump-page") viewer.jumpToPage(button.getAttribute("data-page"));
        else if (action === "retry-pdf") viewer.retry();
    });

    document.addEventListener("change", function (event) {
        var input = event.target.closest('[data-action="jump-page-input"]');
        if (!input) return;
        var viewer = window.ensureBatchPdfViewer(input.getAttribute("data-file-id"));
        if (viewer) viewer.jumpToPage(input.value);
    });

    document.addEventListener("input", function (event) {
        var input = event.target.closest('[data-action="jump-page-input"]');
        if (!input) return;
        var clean = String(input.value || "").replace(/[^0-9]/g, "");
        if (input.value !== clean) input.value = clean;
    });

    document.addEventListener("keydown", function (event) {
        var input = event.target.closest('[data-action="jump-page-input"]');
        if (!input || event.key !== "Enter") return;
        event.preventDefault();
        var viewer = window.ensureBatchPdfViewer(input.getAttribute("data-file-id"));
        if (viewer) viewer.jumpToPage(input.value);
    });

    var dragState = null;
    document.addEventListener("mousedown", function (event) {
        var inner = event.target.closest('[id^="pdf-canvas-inner-"]');
        if (!inner) return;
        var fileId = inner.id.replace("pdf-canvas-inner-", "");
        var wrapper = document.getElementById("pdf-canvas-wrapper-" + fileId);
        if (!wrapper) return;
        dragState = {
            startX: event.clientX,
            startY: event.clientY,
            scrollLeft: wrapper.scrollLeft,
            scrollTop: wrapper.scrollTop,
            wrapper: wrapper,
        };
        event.preventDefault();
    });

    document.addEventListener("mousemove", function (event) {
        if (!dragState) return;
        dragState.wrapper.scrollLeft = dragState.scrollLeft + dragState.startX - event.clientX;
        dragState.wrapper.scrollTop = dragState.scrollTop + dragState.startY - event.clientY;
    });

    document.addEventListener("mouseup", function () {
        dragState = null;
    });

    document.addEventListener("mouseleave", function () {
        dragState = null;
    });

    window.addEventListener("resize", function () {
        window.clearTimeout(window.__batchPdfResizeTimer);
        window.__batchPdfResizeTimer = window.setTimeout(function () {
            var pane = document.querySelector('.verify-pdf-pane.is-active[aria-hidden="false"]');
            if (!pane) return;
            var viewer = window.ensureBatchPdfViewer(pane.getAttribute("data-pdf-file-id"));
            if (viewer) viewer.resizeToContainer(true);
        }, 120);
    });
})();
