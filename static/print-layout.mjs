const PAPER = { a4: [210, 297], a5: [148, 210] };
const MM = 72 / 25.4;
const MARGIN = 4.23 * MM;
const MAX_PDF_SIZE = 60 * 1024 * 1024;
const MAX_IMAGE_PIXELS = 36_000_000;

const byId = id => document.getElementById(id);
const picker = byId('print-file');
const form = picker.form;
const submit = form.querySelector('button[type="submit"]');
const options = byId('layout-options');
const status = byId('layout-status');
const canvas = byId('layout-canvas');
const range = byId('layout-range');
const duplex = form.elements.namedItem('duplex');
const media = byId('layout-media');
const orientation = byId('layout-orientation');
const scale = byId('layout-scale');
const custom = byId('layout-custom');
const perSheet = byId('layout-per-sheet');
const sendMedia = byId('layout-send-media');
const previous = byId('layout-prev');
const next = byId('layout-next');
const vendor = new URL('./print-vendor/', import.meta.url);
let source;
let selectedFile;
let previewRender;
let renderRevision = 0;
let sheetIndex = 0;
let preparing = false;
let preparedFile;
let pdfTools;
let writerPromise;

function showStatus(message, error = false) {
  status.hidden = !message;
  status.textContent = message;
  status.classList.toggle('layout-message-error', error);
}

function openPdfTools() {
  pdfTools ??= import(new URL('pdf.min.mjs', vendor)).then(pdf => {
    pdf.GlobalWorkerOptions.workerSrc = new URL('pdf.worker.min.mjs', vendor).href;
    return pdf;
  });
  return pdfTools;
}

function openWriter() {
  writerPromise ??= new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = new URL('pdf-lib.min.js', vendor).href;
    script.onload = () => resolve(window.PDFLib);
    script.onerror = () => reject(new Error('Не удалось загрузить подготовку PDF. Обновите страницу.'));
    document.head.append(script);
  });
  return writerPromise;
}

function parsePages(value, total) {
  if (!value.trim()) return Array.from({ length: total }, (_, index) => index + 1);
  const selected = new Set();
  for (const token of value.split(',')) {
    const interval = /^\s*(\d+)(?:\s*[-–—]\s*(\d+))?\s*$/.exec(token);
    const first = Number(interval?.[1]);
    const last = Number(interval?.[2] ?? interval?.[1]);
    if (!interval || first < 1 || last < first || last > total) {
      throw new Error(`Укажите страницы от 1 до ${total}. Пример: 1–3, 7.`);
    }
    for (let page = first; page <= last; page += 1) selected.add(page);
  }
  return [...selected].sort((a, b) => a - b);
}

function layout() {
  const landscape = orientation.value === 'landscape';
  const [short, long] = PAPER[media.value].map(mm => mm * MM);
  const mode = scale.value;
  const percent = Number(mode === 'custom' ? custom.value : mode);
  if (mode === 'custom' && (!Number.isInteger(percent) || percent < 10 || percent > 200)) {
    throw new Error('Введите целый масштаб от 10% до 200%.');
  }
  return {
    paper: media.value,
    width: landscape ? long : short,
    height: landscape ? short : long,
    landscape,
    slots: Number(perSheet.value),
    pages: parsePages(source.kind === 'pdf' ? range.value : '', source.total),
    duplex: duplex.value,
    mode,
    percent,
  };
}

function cell(settings, slot) {
  const fitWidth = settings.width - 2 * MARGIN;
  const fitHeight = settings.height - 2 * MARGIN;
  const columns = settings.landscape ? settings.slots : 1;
  const rows = settings.landscape ? 1 : settings.slots;
  const gap = 2 * MARGIN;
  const width = (fitWidth - gap * (columns - 1)) / columns;
  const height = (fitHeight - gap * (rows - 1)) / rows;
  return {
    x: MARGIN + (slot % columns) * (width + gap),
    y: MARGIN + Math.floor(slot / columns) * (height + gap),
    width,
    height,
  };
}

function placement(settings, area, width, height) {
  const fitScale = Math.min(area.width / width, area.height / height);
  const factor = settings.mode === 'fit' ? fitScale
    : settings.mode === 'auto' ? Math.min(fitScale, 1)
    : settings.percent / 100;
  const w = width * factor;
  const h = height * factor;
  return {
    x: area.x + (area.width - w) / 2,
    y: area.y + (area.height - h) / 2,
    width: w,
    height: h,
    clipped: w > area.width + .01 || h > area.height + .01,
  };
}

function resetSource() {
  renderRevision += 1;
  previewRender?.cancel();
  if (source?.kind === 'pdf') source.task.destroy().catch(() => {});
  if (source?.kind === 'image') source.bitmap.close();
  source = undefined;
  options.hidden = true;
  sheetIndex = 0;
  sendMedia.value = '';
  range.value = '';
  showStatus('');
}

async function loadSelection() {
  const file = picker.files[0];
  if (file === selectedFile) return;
  resetSource();
  selectedFile = file;
  if (!file || !/\.(pdf|png|jpe?g)$/i.test(file.name)) return;
  showStatus('Открываю предпросмотр…');
  try {
    if (/\.pdf$/i.test(file.name)) {
      if (file.size > MAX_PDF_SIZE) throw new Error('PDF больше 60 МиБ.');
      const pdf = await openPdfTools();
      const data = new Uint8Array(await file.arrayBuffer());
      if (file !== selectedFile) return;
      const task = pdf.getDocument({
        data,
        cMapUrl: new URL('cmaps/', vendor).href,
        cMapPacked: true,
        standardFontDataUrl: new URL('standard_fonts/', vendor).href,
        wasmUrl: new URL('wasm/', vendor).href,
        iccUrl: new URL('iccs/', vendor).href,
        isEvalSupported: false,
        enableXfa: false,
      });
      source = { kind: 'pdf', task };
      const document = await task.promise;
      if (file !== selectedFile) return;
      source = { kind: 'pdf', task, document, total: document.numPages, file };
    } else {
      if (file.size > 15 * 1024 * 1024) throw new Error('Изображение больше 15 МиБ.');
      const bitmap = await createImageBitmap(file);
      if (file !== selectedFile) {
        bitmap.close();
        return;
      }
      if (bitmap.width * bitmap.height > MAX_IMAGE_PIXELS) {
        bitmap.close();
        throw new Error('Уменьшите разрешение изображения для предпросмотра.');
      }
      source = { kind: 'image', bitmap, total: 1, file };
    }
    byId('layout-range-row').hidden = source.kind !== 'pdf';
    options.hidden = false;
    await renderPreview();
  } catch (error) {
    if (file !== selectedFile) return;
    resetSource();
    showStatus(error?.name === 'PasswordException'
      ? 'PDF защищён паролем. Предпросмотр недоступен.'
      : 'Предпросмотр недоступен. Можно отправить исходный файл.', true);
  }
}

async function renderPreview(resetIndex = false) {
  if (!source?.total || preparing) return;
  if (resetIndex) sheetIndex = 0;
  byId('layout-custom-row').hidden = scale.value !== 'custom';
  const revision = ++renderRevision;
  previewRender?.cancel();
  let settings;
  try {
    settings = layout();
  } catch (error) {
    showStatus(error.message, true);
    return;
  }
  const current = source;
  const sheetCount = Math.ceil(settings.pages.length / settings.slots);
  sheetIndex = Math.max(0, Math.min(sheetIndex, sheetCount - 1));
  const pages = settings.pages.slice(sheetIndex * settings.slots, (sheetIndex + 1) * settings.slots);
  const dpi = 760 / Math.max(settings.width, settings.height);
  const buffer = document.createElement('canvas');
  buffer.width = Math.ceil(settings.width * dpi);
  buffer.height = Math.ceil(settings.height * dpi);
  const context = buffer.getContext('2d');
  context.fillStyle = '#fff';
  context.fillRect(0, 0, buffer.width, buffer.height);
  context.scale(dpi, dpi);
  let clipped = false;
  try {
    for (const [slot, number] of pages.entries()) {
      const area = cell(settings, slot);
      const pdfPage = current.kind === 'pdf' ? await current.document.getPage(number) : null;
      if (revision !== renderRevision) return;
      const dimensions = pdfPage ? pdfPage.getViewport({ scale: 1 })
        : { width: current.bitmap.width * .75, height: current.bitmap.height * .75 };
      const rect = placement(settings, area, dimensions.width, dimensions.height);
      clipped ||= rect.clipped;
      let image = current.bitmap;
      if (pdfPage) {
        const pageCanvas = document.createElement('canvas');
        const renderScale = 900 / Math.max(dimensions.width, dimensions.height);
        const viewport = pdfPage.getViewport({ scale: renderScale });
        pageCanvas.width = Math.ceil(viewport.width);
        pageCanvas.height = Math.ceil(viewport.height);
        const task = pdfPage.render({ canvas: pageCanvas, canvasContext: pageCanvas.getContext('2d'), viewport });
        previewRender = task;
        await task.promise;
        if (revision !== renderRevision) return;
        image = pageCanvas;
      }
      context.save();
      context.beginPath();
      context.rect(area.x, area.y, area.width, area.height);
      context.clip();
      context.drawImage(image, rect.x, rect.y, rect.width, rect.height);
      context.restore();
      context.strokeStyle = '#55818a';
      context.lineWidth = .55;
      context.setLineDash([2, 2]);
      context.strokeRect(area.x, area.y, area.width, area.height);
    }
  } catch (error) {
    if (revision === renderRevision && error?.name !== 'RenderingCancelledException') {
      showStatus('Не удалось показать этот лист.', true);
    }
    return;
  }
  if (revision !== renderRevision) return;
  canvas.width = buffer.width;
  canvas.height = buffer.height;
  canvas.getContext('2d').drawImage(buffer, 0, 0);
  const doubleSided = ['long', 'short'].includes(settings.duplex);
  const unit = doubleSided ? 'Сторона' : 'Лист';
  byId('layout-position').textContent = `${unit} ${sheetIndex + 1} из ${sheetCount}`;
  previous.disabled = sheetIndex === 0;
  next.disabled = sheetIndex === sheetCount - 1;
  showStatus([
    settings.paper === 'a5' ? 'Проверьте, что в лотке есть A5.' : '',
    clipped ? 'Часть документа выходит за поля и будет обрезана.' : '',
    settings.slots === 2 && !doubleSided
      ? 'На каждом листе будет до двух страниц на лицевой стороне.' : '',
    settings.mode === 'auto' && settings.paper === 'a4' && !settings.landscape
      && settings.slots === 1 && !range.value.trim()
      ? 'В режиме «Авто» окончательный масштаб выбирает принтер.' : '',
    current.kind === 'image' && Number.isFinite(settings.percent)
      ? 'Для изображений 100% соответствует 96 пикселям на дюйм.' : '',
  ].filter(Boolean).join(' '));
}

async function rasterPage(pdfPage) {
  const natural = pdfPage.getViewport({ scale: 1 });
  const viewport = pdfPage.getViewport({ scale: Math.min(2, 2400 / Math.max(natural.width, natural.height)) });
  const pageCanvas = document.createElement('canvas');
  pageCanvas.width = Math.ceil(viewport.width);
  pageCanvas.height = Math.ceil(viewport.height);
  const pdf = await openPdfTools();
  await pdfPage.render({
    canvas: pageCanvas,
    canvasContext: pageCanvas.getContext('2d'),
    viewport,
    intent: 'print',
    annotationMode: pdf.AnnotationMode.ENABLE_STORAGE,
    background: '#ffffff',
  }).promise;
  return imageBytes(pageCanvas);
}

async function imageBytes(imageCanvas) {
  const blob = await new Promise(resolve => imageCanvas.toBlob(resolve, 'image/jpeg', .96));
  if (!blob) throw new Error('Не удалось подготовить изображение.');
  const bytes = await blob.arrayBuffer();
  imageCanvas.width = 0;
  imageCanvas.height = 0;
  return bytes;
}

async function compose(current, settings) {
  const pdfLib = await openWriter();
  const result = await pdfLib.PDFDocument.create();
  const preferences = result.catalog.getOrCreateViewerPreferences();
  preferences.setPrintScaling(pdfLib.PrintScaling.None);
  const binding = {
    long: pdfLib.Duplex.DuplexFlipLongEdge,
    short: pdfLib.Duplex.DuplexFlipShortEdge,
  };
  preferences.setDuplex(binding[settings.duplex] ?? pdfLib.Duplex.Simplex);
  const original = current.kind === 'pdf' ? await pdfLib.PDFDocument.load(await current.file.arrayBuffer()) : null;
  let image;
  if (current.kind === 'image') {
    const imageCanvas = document.createElement('canvas');
    const factor = Math.min(1, 4096 / Math.max(current.bitmap.width, current.bitmap.height));
    imageCanvas.width = Math.max(1, Math.round(current.bitmap.width * factor));
    imageCanvas.height = Math.max(1, Math.round(current.bitmap.height * factor));
    const context = imageCanvas.getContext('2d', { alpha: false });
    context.fillStyle = '#fff';
    context.fillRect(0, 0, imageCanvas.width, imageCanvas.height);
    context.drawImage(current.bitmap, 0, 0, imageCanvas.width, imageCanvas.height);
    image = await result.embedJpg(await imageBytes(imageCanvas));
  }
  let sheet;
  for (const [index, number] of settings.pages.entries()) {
    const slot = index % settings.slots;
    if (slot === 0) sheet = result.addPage([settings.width, settings.height]);
    const area = cell(settings, slot);
    const pdfPage = original ? await current.document.getPage(number) : null;
    const natural = pdfPage ? pdfPage.getViewport({ scale: 1 })
      : { width: current.bitmap.width * .75, height: current.bitmap.height * .75 };
    const rect = placement(settings, area, natural.width, natural.height);
    const bottom = settings.height - rect.y - rect.height;
    sheet.pushOperators(
      pdfLib.pushGraphicsState(),
      pdfLib.rectangle(area.x, settings.height - area.y - area.height, area.width, area.height),
      pdfLib.clip(), pdfLib.endPath(),
    );
    if (image) {
      sheet.drawImage(image, { x: rect.x, y: bottom, width: rect.width, height: rect.height });
    } else {
      const annotations = await pdfPage.getAnnotations({ intent: 'print' });
      if (annotations.length) {
        const flattened = await result.embedJpg(await rasterPage(pdfPage));
        sheet.drawImage(flattened, { x: rect.x, y: bottom, width: rect.width, height: rect.height });
      } else {
        const originalPage = original.getPage(number - 1);
        if (originalPage.node.Contents()) {
          const [left, viewBottom, right, top] = pdfPage.view;
          const embedded = await result.embedPage(originalPage, { left, bottom: viewBottom, right, top });
          const rotation = (pdfPage.rotate % 360 + 360) % 360;
          const turned = rotation === 90 || rotation === 270;
          sheet.drawPage(embedded, {
            x: rect.x + (rotation >= 180 ? rect.width : 0),
            y: bottom + (rotation === 90 || rotation === 180 ? rect.height : 0),
            width: turned ? rect.height : rect.width,
            height: turned ? rect.width : rect.height,
            rotate: pdfLib.degrees(-rotation),
          });
        }
      }
    }
    sheet.pushOperators(pdfLib.popGraphicsState());
    if (pdfPage && (index + 1) % 4 === 0) {
      showStatus(`Подготовка PDF в браузере… ${index + 1} / ${settings.pages.length}`);
      await new Promise(resolve => setTimeout(resolve, 0));
    }
  }
  const bytes = await result.save({ useObjectStreams: true });
  if (bytes.length > MAX_PDF_SIZE) {
    throw new Error('Готовый PDF больше 60 МиБ. Сократите диапазон страниц.');
  }
  return new File([bytes], current.file.name.replace(/\.[^.]+$/, '') + '.pdf', {
    type: 'application/pdf',
  });
}

form.addEventListener('submit', async event => {
  if (preparing) {
    event.preventDefault();
    return;
  }
  if (preparedFile && picker.files[0] === preparedFile) return;
  if (!source?.total || source.file !== picker.files[0]) return;

  const isDefault = scale.value === 'auto' && media.value === 'a4' && orientation.value === 'portrait'
    && perSheet.value === '1' && !range.value.trim();
  if (isDefault) return;

  event.preventDefault();
  preparing = true;
  submit.disabled = true;
  const label = submit.textContent;
  const current = source;
  const controls = [media, orientation, scale, custom, perSheet, range, duplex, previous, next];
  for (const control of controls) control.disabled = true;
  let file;
  let paper;
  try {
    const settings = layout();
    paper = settings.paper;
    submit.textContent = 'Подготовка PDF…';
    showStatus('Подготовка PDF в браузере…');
    file = await compose(current, settings);
  } catch (error) {
    if (current === source) {
      showStatus(error.message?.startsWith('Готовый PDF') || error.message?.startsWith('Укажите')
        || error.message?.startsWith('Введите')
        ? error.message
        : 'Не удалось подготовить макет. Попробуйте уменьшить диапазон или выбрать настройки по умолчанию.', true);
    }
  } finally {
    preparing = false;
    submit.disabled = false;
    submit.textContent = label;
    for (const control of controls) control.disabled = false;
  }
  if (!file || current !== source) return;
  const transfer = new DataTransfer();
  transfer.items.add(file);
  picker.files = transfer.files;
  preparedFile = picker.files[0];
  sendMedia.value = paper;
  form.requestSubmit(submit);
}, { capture: true });

picker.addEventListener('change', () => {
  preparedFile = undefined;
  loadSelection();
});
let settingsTimer;
for (const control of [media, orientation, scale, custom, perSheet, range, duplex]) {
  control.addEventListener('input', () => {
    clearTimeout(settingsTimer);
    settingsTimer = setTimeout(() => renderPreview(true), 120);
  });
}
previous.addEventListener('click', () => {
  sheetIndex -= 1;
  renderPreview();
});
next.addEventListener('click', () => {
  sheetIndex += 1;
  renderPreview();
});
window.addEventListener('pageshow', event => {
  if (event.persisted && preparedFile) {
    const transfer = new DataTransfer();
    transfer.items.add(selectedFile);
    picker.files = transfer.files;
    preparedFile = undefined;
    sendMedia.value = '';
    picker.dispatchEvent(new Event('change', { bubbles: true }));
    renderPreview();
  }
  loadSelection();
});
loadSelection();
