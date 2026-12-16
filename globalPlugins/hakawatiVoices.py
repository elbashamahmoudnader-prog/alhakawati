# -*- coding: utf-8 -*-
# الحكواتي: قائمة NVDA+N ← Preferences ← الحكواتي، ومدير الأصوات.
#
#   NVDA+Alt+D  مدير الأصوات
#   NVDA+Alt+A  اختبار الصوت
#   NVDA+Alt+S  حالة المحرك
#
# مفيش أي تنزيل بيحصل من غير ما المستخدم يدوس «تنزيل».
# كل التنزيل في thread، والواجهة بتتحدث بـ wx.CallAfter، فـ NVDA ما بيتجمدش.

import hashlib
import json
import re
import os
import sys
import threading
import time
import types

import urllib.error
import urllib.request

import config
import globalPluginHandler
import gui
import nvwave
import ui
import wx
from logHandler import log

import os as _os
import sys as _sys
import time as _time
import traceback as _traceback


def _hakaVersion():
	"""Add-on version, read straight from manifest.ini."""
	try:
		path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "manifest.ini")
		with open(path, "r", encoding="utf-8") as manifestFile:
			for line in manifestFile:
				if line.strip().startswith("version"):
					return line.split("=", 1)[1].strip()
	except Exception:
		pass
	return "?"


#: Where the log ended up, and how many writes failed. The status command
#: reports this, so a log that is not being written is never a silent mystery.
LOG_STATE = {"path": None, "failed": 0}


#: Lines with these prefixes are copied to NVDA's own log as well (NVDA menu,
#: Tools, View log). The very frequent lines (every synthesized phrase) stay out
#: of it, so the log stays readable.
NVDA_LOG_PREFIXES = (
	"loaded:",
	"ready:",
	"start:",
	"ok:",
	"load:",
	"engine:",
	"check():",
	"status:",
	"dialog:",
	"download:",
	"voice:",
	"preview:",
	"egyptian:",
	"FAILED:",
	"warning:",
)


#: How many times the same line may reach NVDA's log before it is dropped, so a
#: voice that keeps failing cannot bury the log in thousands of repeats.
_NVDA_LOG_REPEATS = 3
_nvdaLogSeen = {}


def _toNvdaLog(message, exc):
	"""Mirror one line into NVDA's own log. Never raises, and repeats are cut."""
	try:
		key = message[:80]
		seen = _nvdaLogSeen.get(key, 0)
		if seen >= _NVDA_LOG_REPEATS:
			return
		_nvdaLogSeen[key] = seen + 1
		if exc is not None:
			log.error(
				"الحكواتي: %s" % message,
				exc_info=(type(exc), exc, getattr(exc, "__traceback__", None)),
			)
		elif message.startswith(NVDA_LOG_PREFIXES):
			log.info("الحكواتي: %s" % message)
	except Exception:
		pass


def _logTargets():
	"""Where the debug log is written, most useful first."""
	folders = []
	appData = _os.environ.get("APPDATA")
	if appData:
		folders.append(_os.path.join(appData, "nvda", "alhakawati"))
	folders.append(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
	folders.append(_os.environ.get("TEMP") or _os.environ.get("TMP") or "/tmp")
	return [_os.path.join(folder, "haka-debug.log") for folder in folders]


def _hakaLog(message, exc=None, mirror=True):
	"""Append one line (and an optional traceback) to haka-debug.log.

	Three places are tried in order: the add-on's own data folder under
	%APPDATA%/nvda/alhakawati (always writable), the add-on folder itself,
	and the temp folder. Logging never raises: a broken log must never break
	the add-on.

	NVDA's own log gets the same line first, before any file is touched, so a
	debug file that cannot be written never hides what happened.
	"""
	if mirror:
		_toNvdaLog(message, exc)
	try:
		stamp = _time.strftime("%Y-%m-%d %H:%M:%S")
		line = "%s | v%s | %s" % (stamp, _hakaVersion(), message)
		if exc is not None:
			try:
				line += "\n" + "".join(_traceback.format_exception(type(exc), exc, exc.__traceback__))
			except Exception:
				line += "\n" + repr(exc)
		for path in _logTargets():
			try:
				folder = _os.path.dirname(path)
				if not _os.path.isdir(folder):
					_os.makedirs(folder, exist_ok=True)
				with open(path, "a", encoding="utf-8") as logFile:
					logFile.write(line + "\n")
				LOG_STATE["path"] = path
				return True
			except Exception:
				continue
	except Exception:
		pass
	LOG_STATE["failed"] += 1
	return False


def _shortPath(path):
	"""The Windows 8.3 form of a path (pure ASCII), or the path unchanged.

	piper.exe is a native program: it gets its file names from the ANSI
	command line, so a user folder whose name is written in Arabic can stop
	it from opening the model or the eSpeak data. The short form of the same
	path is ASCII and always works.
	"""
	if not path or _os.name != "nt":
		return path
	try:
		import ctypes
		from ctypes import wintypes

		getShortPathName = ctypes.windll.kernel32.GetShortPathNameW
		getShortPathName.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
		getShortPathName.restype = wintypes.DWORD
		needed = getShortPathName(path, None, 0)
		if not needed:
			return path
		buffer = ctypes.create_unicode_buffer(needed)
		if not getShortPathName(path, buffer, needed):
			return path
		return buffer.value or path
	except Exception:
		return path



try:
	from synthDrivers import piperArabic
	_hakaLog("loaded: the synthesizer driver module (globalPlugins side)")
except Exception as driverError:
	_hakaLog("FAILED: globalPlugins could not import synthDrivers.piperArabic", driverError)
	log.error("الحكواتي: could not import the synthesizer driver", exc_info=True)
	piperArabic = None

# ----- download manager (inside this module on purpose: NVDA loads every
# file in globalPlugins as a plugin, so a helper file there breaks the add-on) -----

CHUNK = 64 * 1024
USER_AGENT = "NVDA-Hakawati/0.7"


class DownloadCancelled(Exception):
	pass


def _sha256(path):
	digest = hashlib.sha256()
	with open(path, "rb") as source:
		for block in iter(lambda: source.read(1024 * 256), b""):
			digest.update(block)
	return digest.hexdigest()


class VoiceDownloadJob(object):
	"""Download one catalog voice, with pause, resume and cancel."""

	def __init__(self, entry, targetDir, progress=None, onFinished=None, onFailed=None, onCancelled=None):
		self.entry = entry
		self.targetDir = targetDir
		self.progress = progress or (lambda percent, message: None)
		self.onFinished = onFinished or (lambda: None)
		self.onFailed = onFailed or (lambda message: None)
		self.onCancelled = onCancelled or (lambda: None)
		self._paused = threading.Event()
		self._cancelled = threading.Event()
		self._thread = None
		self._partials = []
		self.state = "idle"  # idle | running | paused | done | failed | cancelled

	# ----- control -----

	def start(self):
		if self._thread is not None and self._thread.is_alive():
			return
		self.state = "running"
		self._thread = threading.Thread(target=self._run, name="hakawati-download", daemon=True)
		self._thread.start()

	def pause(self):
		if self.state == "running":
			self._paused.set()
			self.state = "paused"

	def resume(self):
		if self.state == "paused":
			self._paused.clear()
			self.state = "running"

	def cancel(self):
		self._cancelled.set()
		self._paused.clear()

	# ----- worker -----

	def _check(self):
		if self._cancelled.is_set():
			raise DownloadCancelled()
		while self._paused.is_set():
			if self._cancelled.is_set():
				raise DownloadCancelled()
			time.sleep(0.15)

	def _cleanup(self):
		for path in self._partials:
			try:
				if os.path.isfile(path):
					os.remove(path)
			except OSError:
				pass
		self._partials = []

	def _run(self):
		try:
			os.makedirs(self.targetDir, exist_ok=True)
			files = self.entry.get("files") or []
			if not files:
				raise ValueError("مفيش ملفات في القائمة للصوت ده")
			for index, fileInfo in enumerate(files):
				self._check()
				self._fetchFile(fileInfo, index, len(files))
			self.state = "done"
			self.progress(100, "خلص التنزيل")
			self.onFinished()
		except DownloadCancelled:
			self._cleanup()
			self.state = "cancelled"
			self.onCancelled()
		except Exception as error:
			self._cleanup()
			self.state = "failed"
			self.onFailed(str(error))

	def _sourcesFor(self, fileInfo):
		"""Ordered download sources: a direct URL first, split parts as backup."""
		sources = []
		if fileInfo.get("url"):
			sources.append(("direct", {"url": fileInfo["url"]}))
		if fileInfo.get("parts"):
			sources.append(("parts", {"parts": fileInfo["parts"]}))
		return sources

	def _fetchFile(self, fileInfo, index, total):
		name = fileInfo.get("name")
		if not name:
			raise ValueError("بيانات ناقصة في قائمة الأصوات")
		destination = os.path.join(self.targetDir, name)
		expected = (fileInfo.get("sha256") or "").lower()
		if expected and os.path.isfile(destination) and _sha256(destination) == expected:
			return
		partial = destination + ".part"
		sources = self._sourcesFor(fileInfo)
		if not sources:
			raise ValueError("مفيش مصدر للملف %s" % name)
		lastError = None
		for label, source in sources:
			self._check()
			if partial not in self._partials:
				self._partials.append(partial)
			try:
				self._fetchFromSource(fileInfo, source, label, partial, expected, index, total)
				_hakaLog("download: %s ok from %s" % (name, label))
				return
			except DownloadCancelled:
				raise
			except Exception as error:
				lastError = error
				_hakaLog("download: source %s failed for %s: %s" % (label, name, error))
				for path in list(self._partials):
					try:
						if os.path.isfile(path):
							os.remove(path)
					except OSError:
						pass
				self._partials = []
		raise lastError or ValueError("كل المصادر فشلت للملف %s" % name)

	def _fetchFromSource(self, fileInfo, source, label, partial, expected, index, total):
		name = fileInfo.get("name")
		base = float(index) / max(1, total) * 100.0
		span = 100.0 / max(1, total)

		def report(percent, message):
			self.progress(int(base + span * percent / 100.0), message)

		if "url" in source:
			self._stream(source["url"], partial, fileInfo.get("size", 0), lambda percent, message: report(percent, message or ("بننزّل %s" % name)))
		else:
			parts = source["parts"]
			mode = "ab" if os.path.isfile(partial) and os.path.getsize(partial) > 0 else "wb"
			for partIndex, part in enumerate(parts):
				partPath = "%s.%d" % (partial, partIndex)
				if partPath not in self._partials:
					self._partials.append(partPath)
				partHash = (part.get("sha256") or "").lower()
				if not (partHash and os.path.isfile(partPath) and _sha256(partPath) == partHash):
					self._stream(
						part["url"],
						partPath,
						part.get("size", 0),
						lambda percent, message, partIndex=partIndex: report(
							(partIndex + percent / 100.0) / len(parts) * 100.0,
							"بننزّل الجزء %d من %d" % (partIndex + 1, len(parts)),
						),
					)
					if partHash and _sha256(partPath) != partHash:
						raise ValueError("الجزء %d نزل مش مطابق" % (partIndex + 1))
				with open(partPath, "rb") as sourceFile, open(partial, mode) as target:
					while True:
						block = sourceFile.read(1024 * 256)
						if not block:
							break
						target.write(block)
				mode = "ab"
				try:
					os.remove(partPath)
				except OSError:
					pass
				if partPath in self._partials:
					self._partials.remove(partPath)

		self._check()
		if expected and _sha256(partial) != expected:
			raise ValueError("الملف اللي نزل مش مطابق للبصمة")
		os.replace(partial, destination_of(partial))
		if partial in self._partials:
			self._partials.remove(partial)

	def _stream(self, url, destination, expectedSize, progress):
		"""Download url into destination, resuming from whatever is already there.

		Raises a clear error when the server answers with a web page instead of
		the file (Google Drive does that when it wants a confirmation cookie).
		"""
		position = os.path.getsize(destination) if os.path.isfile(destination) else 0
		if expectedSize and position > expectedSize:
			position = 0
		while True:
			self._check()
			headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
			if position:
				headers["Range"] = "bytes=%d-" % position
			request = urllib.request.Request(url, headers=headers)
			response = urllib.request.urlopen(request, timeout=30)
			try:
				status = getattr(response, "status", 200)
				contentType = (response.headers.get("Content-Type") or "").lower()
				finalUrl = response.geturl()
				_hakaLog("download: %s -> %s (%s, %s)" % (
					url.split("?")[0][:90], finalUrl.split("?")[0][:90], status, contentType or "no type",
				))
				if "text/html" in contentType or "application/xhtml" in contentType:
					snippet = response.read(400)
					text = snippet.decode("utf-8", "replace").replace("\n", " ")[:200]
					_hakaLog("download: server sent a web page instead of the file; first 200 chars: %s" % text)
					raise ValueError("السيرفر رجّع صفحة ويب مش الملف (محتاج تسجيل دخول أو تأكيد)")
				if position and status != 206:
					position = 0
				contentLength = int(response.headers.get("Content-Length") or 0)
				total = expectedSize or (position + contentLength)
				with open(destination, "ab" if position else "wb") as target:
					while True:
						if self._cancelled.is_set():
							raise DownloadCancelled()
						if self._paused.is_set():
							break
						block = response.read(CHUNK)
						if not block:
							break
						if position == 0 and target.tell() == 0:
							head = block[:20].lstrip().lower()
							if head.startswith(b"<!doctype") or head.startswith(b"<html"):
								text = block[:200].decode("utf-8", "replace").replace("\n", " ")
								_hakaLog("download: HTML body where the file should be; first 200 chars: %s" % text)
								raise ValueError("السيرفر رجّع صفحة ويب مش الملف")
						target.write(block)
						position += len(block)
						if total:
							progress(min(99.0, position * 100.0 / total), None)
			finally:
				try:
					response.close()
				except Exception:
					pass
			if self._paused.is_set():
				continue
			break
		if expectedSize and position != expectedSize:
			raise ValueError("التنزيل وقف قبل الآخر (%d من %d)" % (position, expectedSize))


def destination_of(partial):
	"""The final file name for a .part file."""
	return partial[:-5] if partial.endswith(".part") else partial


PREVIEW_TEXT = (
	"أهلا بيك. أنا الحكواتي، وبقرا لك كل حاجة على الجهاز من غير إنترنت. "
	"جرّب تسمعني وأنا بقرا جملة زي دي."
)

#: The one sentence every voice reads when the user asks to hear a sample.
#: No name in it: this add-on is not only for one person, and the male and the
#: female voice read the exact same words so the comparison is fair.
SAMPLE_TEXT = (
	"أهلاً بيك في الحكواتي. صوت مصري، بيقرا العربي والإنجليزي زي Windows، "
	"ومن غير إنترنت."
)

TEST_SENTENCE = SAMPLE_TEXT

STATUS_INSTALLED = "متثبت"
STATUS_MISSING = "مش متثبت"
STATUS_DOWNLOADING = "بينزل"


def _humanSize(size):
	try:
		size = int(size)
	except Exception:
		return ""
	if size >= 1024 * 1024:
		return "%.1f ميجا" % (size / (1024.0 * 1024.0))
	if size >= 1024:
		return "%.0f كيلو" % (size / 1024.0)
	return "%d بايت" % size


def _lineFor(entry, status):
	return "%s — لهجة %s — %s — %s" % (
		entry.get("name", entry.get("id", "?")),
		entry.get("dialect", "؟"),
		_humanSize(entry.get("sizeBytes", 0)),
		status,
	)


def _isDestroyed(window):
	"""True when a wx window has been destroyed. Never raises."""
	try:
		return bool(wx.IsDestroyed(window))
	except Exception:
		return False


def _callIfAlive(window, callback, *args):
	"""Run callback on the GUI thread only while the window still exists."""
	def run():
		if _isDestroyed(window):
			return
		try:
			callback(*args)
		except Exception:
			_hakaLog("FAILED: a download callback raised", _sys.exc_info()[1])

	try:
		wx.CallAfter(run)
	except Exception:
		_hakaLog("FAILED: could not queue a download callback", _sys.exc_info()[1])


def _setListName(listBox, name):
	"""Give a list a name NVDA can announce when the focus lands on it."""
	try:
		listBox.SetName(name)
	except Exception:
		pass


class VoicesDialog(wx.Dialog):
	"""مدير الأصوات: قائمة، تنزيل، إيقاف مؤقت، استكمال، إلغاء، حذف."""

	def __init__(self, parent):
		super().__init__(parent, title="إدارة أصوات الحكواتي")
		self.entries = list(piperArabic.loadCatalog()) if piperArabic else []
		for entry in EGY_ENTRIES:
			self.entries.append(dict(entry))
		self.job = None
		self._egyBusy = False
		self._egyPreviewWhenReady = False
		self._statuses = {}
		for entry in self.entries:
			self._statuses[entry.get("id")] = STATUS_INSTALLED if self._installed(entry) else STATUS_MISSING
		self._build()
		self.Bind(wx.EVT_CLOSE, self.onClose)
		wx.CallAfter(self._focusList)

	# ----- build -----

	def _build(self):
		panel = wx.Panel(self)
		mainSizer = wx.BoxSizer(wx.VERTICAL)
		mainSizer.Add(wx.StaticText(panel, label="الأصوات المتاحة:"), 0, wx.LEFT | wx.TOP, 8)
		self.listBox = wx.ListBox(panel, choices=self._choices() or ["مفيش أصوات في القائمة"])
		_setListName(self.listBox, "الأصوات المتاحة")
		if self.entries:
			self.listBox.SetSelection(0)
		mainSizer.Add(self.listBox, 1, wx.EXPAND | wx.ALL, 8)
		self.status = wx.StaticText(panel, label="اختار صوت واضغط تنزيل.")
		mainSizer.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
		self.gauge = wx.Gauge(panel, range=100)
		mainSizer.Add(self.gauge, 0, wx.EXPAND | wx.ALL, 8)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.downloadButton = wx.Button(panel, label="تنزيل")
		self.pauseButton = wx.Button(panel, label="إيقاف مؤقت")
		self.resumeButton = wx.Button(panel, label="استكمال")
		self.cancelButton = wx.Button(panel, label="إلغاء")
		self.previewButton = wx.Button(panel, label="استماع للصوت المختار")
		self.deleteButton = wx.Button(panel, label="حذف")
		self.closeButton = wx.Button(panel, id=wx.ID_CANCEL, label="إغلاق")
		for button in (
			self.downloadButton,
			self.previewButton,
			self.pauseButton,
			self.resumeButton,
			self.cancelButton,
			self.deleteButton,
			self.closeButton,
		):
			buttons.Add(button, 0, wx.ALL, 4)
		mainSizer.Add(buttons, 0, wx.ALIGN_CENTER | wx.BOTTOM, 8)
		panel.SetSizer(mainSizer)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizerAndFit(outer)
		self.SetSize((640, 420))
		self.Centre()
		self.downloadButton.Bind(wx.EVT_BUTTON, self.onDownload)
		self.pauseButton.Bind(wx.EVT_BUTTON, self.onPause)
		self.resumeButton.Bind(wx.EVT_BUTTON, self.onResume)
		self.cancelButton.Bind(wx.EVT_BUTTON, self.onCancel)
		self.previewButton.Bind(wx.EVT_BUTTON, self.onPreview)
		self.deleteButton.Bind(wx.EVT_BUTTON, self.onDelete)
		self.closeButton.Bind(wx.EVT_BUTTON, self.onClose)
		self.listBox.Bind(wx.EVT_LISTBOX, self.onSelectionChanged)
		self._updateButtons()

	def onSelectionChanged(self, event):
		"""Keep the buttons honest and say the state of the voice just picked."""
		try:
			self._updateButtons()
			entry = self._selectedEntry()
			if entry is not None:
				installed = self._installed(entry)
				self.status.SetLabel(
					"%s — %s" % (entry.get("name", ""), "متثبت على الجهاز" if installed else "مش متثبت، اضغط تنزيل"),
				)
		except Exception:
			_hakaLog("FAILED: selection change handler", _sys.exc_info()[1])

	def ShowModal(self):
		"""Show the dialog, then put the keyboard focus on the voice list."""
		wx.CallAfter(self._focusList)
		wx.CallAfter(
			ui.message,
			"نافذة إدارة أصوات الحكواتي. اختار صوت من الليستة، وبعدين تنزيل أو استماع للصوت المختار. الصوت المصري موجود في آخر الليستة.",
		)
		result = super().ShowModal()
		_hakaLog("dialog: closed with %s" % result)
		return result

	def _choices(self):
		return [_lineFor(entry, self._statuses.get(entry.get("id"), STATUS_MISSING)) for entry in self.entries]

	def _focusList(self):
		try:
			self.listBox.SetFocus()
		except Exception:
			pass

	def _installed(self, entry):
		try:
			if entry.get("kind") == "egyptian":
				return _egyReady()
			return bool(piperArabic and piperArabic.isInstalled(entry))
		except Exception:
			return False

	def _refreshList(self):
		choices = self._choices()
		selection = self.listBox.GetSelection()
		for index, text in enumerate(choices):
			if index < self.listBox.GetCount():
				self.listBox.SetString(index, text)
		if 0 <= selection < self.listBox.GetCount():
			self.listBox.SetSelection(selection)

	def _updateButtons(self):
		entry = self._selectedEntry()
		installed = bool(entry) and self._installed(entry)
		running = self.job is not None and self.job.state in ("running", "paused")
		busy = running or getattr(self, "_egyBusy", False)
		self.downloadButton.Enable(bool(entry) and not installed and not busy)
		self.pauseButton.Enable(running and self.job.state == "running")
		self.resumeButton.Enable(running and self.job.state == "paused")
		self.cancelButton.Enable(running)
		self.deleteButton.Enable(installed and not busy)
		self.previewButton.Enable(bool(entry) and not busy)

	def onDownload(self, event):
		entry = self._selectedEntry()
		if entry is None:
			ui.message("اختار صوت من الليستة الأول.")
			return
		if entry.get("kind") == "egyptian":
			if _egyReady():
				ui.message("الصوت المصري متثبت خلاص.")
				return
			self._startEgyptianDownload()
			return
		if piperArabic is None:
			_hakaLog("download: the driver module is not loaded")
			ui.message("مدير التنزيل مش محمّل. راجع سجل NVDA.")
			return
		if self._installed(entry):
			ui.message("الصوت ده متثبت خلاص.")
			return
		target = piperArabic._userVoicesDir()
		voiceId = entry.get("id")
		self._statuses[voiceId] = STATUS_DOWNLOADING
		self._refreshList()
		self.gauge.SetValue(0)
		self.job = VoiceDownloadJob(
			entry,
			target,
			progress=lambda percent, message: wx.CallAfter(self._onProgress, percent, message),
			onFinished=lambda: wx.CallAfter(self._onFinished, entry),
			onFailed=lambda message: wx.CallAfter(self._onFailed, entry, message),
			onCancelled=lambda: wx.CallAfter(self._onCancelled, entry),
		)
		self.job.start()
		self._updateButtons()
		_hakaLog("download: started %s into %s" % (voiceId, target))
		ui.message("بدأ تنزيل صوت %s. تقدر توقف مؤقت أو تلغي من الأزرار." % entry.get("name", ""))

	def _selectedEntry(self):
		if not self.entries:
			return None
		index = self.listBox.GetSelection()
		if index < 0 or index >= len(self.entries):
			return None
		return self.entries[index]

	def onPause(self, event):
		if self.job is not None:
			self.job.pause()
			self.status.SetLabel("التنزيل متوقف مؤقتا. اضغط استكمال عشان نكمل من نفس المكان.")
			ui.message("التنزيل اتوقف مؤقتا.")
			self._updateButtons()

	def onResume(self, event):
		if self.job is not None:
			self.job.resume()
			self.status.SetLabel("بنكمل التنزيل من نفس المكان...")
			ui.message("بنكمل التنزيل.")
			self._updateButtons()

	def onCancel(self, event):
		if self.job is not None:
			self.job.cancel()
			self.status.SetLabel("بنلغي التنزيل وننضف الملفات الناقصة...")
			ui.message("بنلغي التنزيل.")
			self._updateButtons()

	def onPreview(self, event):
		"""Play a short sample of the selected voice, without touching NVDA's voice."""
		entry = self._selectedEntry()
		if entry is None:
			ui.message("اختار صوت من الليستة الأول.")
			return
		if entry.get("kind") == "egyptian":
			if _egyReady():
				self._playEgyptian(entry)
			else:
				_hakaLog("preview: the egyptian pack is not unpacked yet, downloading it first")
				self._startEgyptianDownload(thenPreview=True, entry=entry)
			return
		if piperArabic is None:
			ui.message("مدير الأصوات مش محمّل. راجع سجل NVDA.")
			return
		if self._installed(entry):
			self._playPreview(entry)
			return
		self._previewWhenReady = entry.get("id")
		_hakaLog("preview: %s is not installed, downloading it first" % entry.get("id"))
		ui.message("الصوت ده مش متثبت. بننزّله الأول وبعدها هسمعك عينة.")
		self.onDownload(None)

	def _playPreview(self, entry):
		name = entry.get("name", "")
		voiceId = entry.get("id")
		_hakaLog("preview: playing a sample with %s" % voiceId)
		ui.message("عينة من صوت %s" % name)

		def run():
			try:
				piperArabic.speakToPlayer(PREVIEW_TEXT, voiceId=voiceId)
			except Exception:
				_hakaLog("preview: failed", _sys.exc_info()[1])
				wx.CallAfter(ui.message, "مش قادر أشغل العينة.")

		threading.Thread(target=run, name="hakawatiPreview", daemon=True).start()

	# ----- the Egyptian voice: a whole pack rather than one piper model -----

	def _startEgyptianDownload(self, thenPreview=False, entry=None):
		cancel = _egyJobStart()
		if cancel is None:
			ui.message("الشحنة المصرية بتتنزل دلوقتي، استنى لما تخلص.")
			return
		self._egyBusy = True
		self._egyPreviewWhenReady = thenPreview
		self._egyPreviewEntry = entry
		for voiceId in EGY_IDS:
			self._statuses[voiceId] = STATUS_DOWNLOADING
		self._refreshList()
		self._updateButtons()
		self.gauge.SetValue(0)
		self.status.SetLabel("بننزّل الشحنة المصرية...")
		_hakaLog("egyptian: download started from the voice manager")
		ui.message("بننزّل الشحنة المصرية، حوالي 70 ميجا، وهقولك عند كل جزء يخلص.")

		def progress(percent, message):
			_callIfAlive(self, self._onEgyptianProgress, percent, message)

		def run():
			ok = False
			try:
				_egyDownload(progress, cancel)
				ok = True
			except _DownloadCancelled:
				_hakaLog("egyptian: download cancelled by the user")
			except Exception:
				_hakaLog("egyptian: download failed", _sys.exc_info()[1])
			finally:
				_egyJobFinish()
			_callIfAlive(self, self._onEgyptianDone, ok)

		threading.Thread(target=run, name="hakawati-egyptian-download", daemon=True).start()

	def _onEgyptianProgress(self, percent, message):
		if _isDestroyed(self):
			return
		try:
			self.gauge.SetValue(max(0, min(100, int(percent))))
			if message:
				self.status.SetLabel(message)
				ui.message(message)
		except Exception:
			pass

	def _onEgyptianDone(self, ok):
		self._egyBusy = False
		if _isDestroyed(self):
			_hakaLog("egyptian: the voice manager was closed, the result is only logged")
			return
		for voiceId in EGY_IDS:
			self._statuses[voiceId] = STATUS_INSTALLED if ok else STATUS_MISSING
		self._refreshList()
		self._updateButtons()
		if not ok:
			self.status.SetLabel("تنزيل الشحنة المصرية مكملش.")
			ui.message("تنزيل الشحنة المصرية مكملش. التفاصيل في haka-debug.log")
			return
		self.gauge.SetValue(100)
		self.status.SetLabel("الشحنة المصرية نزلت واتفكت.")
		ui.message("الشحنة المصرية نزلت واتفكت.")
		if getattr(self, "_egyPreviewWhenReady", False):
			self._egyPreviewWhenReady = False
			self._playEgyptian(getattr(self, "_egyPreviewEntry", None))

	def _playEgyptian(self, entry=None):
		voiceIndex = 0
		name = "الصوت المصري"
		if entry:
			voiceIndex = int(entry.get("voiceIndex", 0))
			name = entry.get("name") or name
		_hakaLog("egyptian: playing the sample for voice %d from the voice manager" % voiceIndex)
		ui.message("عينة من صوت %s." % name)

		def run():
			try:
				_egySpeak(voiceIndex=voiceIndex)
			except Exception:
				_hakaLog("egyptian: sample failed", _sys.exc_info()[1])
				wx.CallAfter(ui.message, "مش قادر أشغل الصوت المصري. التفاصيل في haka-debug.log")
				return
			wx.CallAfter(ui.message, "خلصت العينة المصرية.")

		threading.Thread(target=run, name="hakawati-egyptian-sample", daemon=True).start()

	def _deleteEgyptian(self):
		import shutil

		root = _egyDir()
		try:
			shutil.rmtree(root)
		except OSError:
			_hakaLog("egyptian: could not delete the pack", _sys.exc_info()[1])
			ui.message("مش قادر أحذف ملفات الصوت المصري. يمكن يكون مستخدم دلوقتي.")
			return
		for voiceId in EGY_IDS:
			self._statuses[voiceId] = STATUS_MISSING
		self._refreshList()
		self._updateButtons()
		self.status.SetLabel("الصوت المصري اتحذف من الجهاز.")
		ui.message("الصوت المصري اتحذف من الجهاز.")

	def onDelete(self, event):
		entry = self._selectedEntry()
		if entry is None:
			return
		if not self._installed(entry):
			ui.message("الصوت ده مش متثبت أصلًا.")
			return
		if entry.get("kind") == "egyptian":
			self._deleteEgyptian()
			return
		if piperArabic is None:
			return
		try:
			piperArabic.deleteVoice(entry)
		except Exception:
			log.error("الحكواتي: could not delete the voice", exc_info=True)
			ui.message("مش قادر أحذف ملفات الصوت. يمكن يكون مستخدم دلوقتي.")
			return
		self._statuses[entry.get("id")] = STATUS_MISSING
		self._refreshList()
		self._updateButtons()
		self.status.SetLabel("الصوت اتحذف. اضغط تنزيل لو عايز تنزّله تاني.")
		ui.message("صوت %s اتحذف من الجهاز." % entry.get("name", ""))

	def onClose(self, event):
		if self.job is not None and self.job.state in ("running", "paused"):
			self.job.cancel()
		if getattr(self, "_egyBusy", False):
			# The dialog is going away: stop the pack download at the next block
			# and keep the files, so a later attempt resumes instead of starting
			# over, and nothing is queued onto a destroyed window.
			_hakaLog("egyptian: the voice manager closed during the download, cancelling")
			_egyJobCancel()
		try:
			self.EndModal(wx.ID_CANCEL)
		except Exception:
			self.Destroy()

	# ----- callbacks from the worker -----

	def _onProgress(self, percent, message):
		try:
			self.gauge.SetValue(max(0, min(100, int(percent))))
			if message:
				self.status.SetLabel(message)
		except Exception:
			pass

	def _onFinished(self, entry):
		self._statuses[entry.get("id")] = STATUS_INSTALLED
		if getattr(self, "_previewWhenReady", None) == entry.get("id"):
			self._previewWhenReady = None
			self._playPreview(entry)
		self._refreshList()
		self.job = None
		self.gauge.SetValue(100)
		self.status.SetLabel("الصوت نزل واتأكد منه. اضغط NVDA مع Ctrl مع S واختار الحكواتي.")
		self._updateButtons()
		ui.message("صوت %s نزل واتأكد منه." % entry.get("name", ""))

	def _onFailed(self, entry, message):
		self._statuses[entry.get("id")] = STATUS_MISSING
		self._refreshList()
		self.job = None
		self.status.SetLabel("التنزيل مكملش: %s" % (message or "خطأ في الشبكة"))
		self._updateButtons()
		ui.message("التنزيل مكملش. اتأكد من الإنترنت وجرب تاني.")

	def _onCancelled(self, entry):
		self._statuses[entry.get("id")] = STATUS_MISSING
		self._refreshList()
		self.job = None
		self.gauge.SetValue(0)
		self.status.SetLabel("التنزيل اتلغى واتنضفت الملفات الناقصة.")
		self._updateButtons()
		ui.message("التنزيل اتلغى.")




# ----- الصوت المصري (tiny-voca ONNX) -----

#: One file, one host: the pack is a release asset of the project's own
#: repository. It used to be three Google Drive parts, and on 2026-12-14 the
#: middle part was deleted from the account, so every new install failed with
#: a 404 halfway through the download. A release asset belongs to the project
#: and cannot disappear like that.
EGY_PACK_URL = (
	"https://github.com/elbashamahmoudnader-prog/alhakawati/releases/download/"
	"v0.9.51/alhakawati-egyptian-pack.tar.gz"
)
EGY_PACK_SIZE = 68244851
EGY_ARCHIVE_SHA = "f57490de359642a7d429470d345f239c70bc4a9d2916d59b83a2c9b380f04044"
EGY_SAMPLE = SAMPLE_TEXT


#: The Egyptian pack shows up in the voice manager like any other voice, even
#: though it is a whole speech engine rather than one piper model. The model has
#: exactly two speakers: index 0 is the male voice and index 1 the female one.
EGY_ENTRIES = (
	{
		"id": "egyptian",
		"name": "مصري — راجل (صوت مصري جديد)",
		"dialect": "مصري",
		"language": "ar-EG",
		"kind": "egyptian",
		"voiceIndex": 0,
		"sizeBytes": 68244851,
		"model": "",
	},
	{
		"id": "egyptian-female",
		"name": "مصري — ست (صوت مصري جديد)",
		"dialect": "مصري",
		"language": "ar-EG",
		"kind": "egyptian",
		"voiceIndex": 1,
		"sizeBytes": 68244851,
		"model": "",
	},
)
EGY_ENTRY = EGY_ENTRIES[0]
EGY_IDS = tuple(entry["id"] for entry in EGY_ENTRIES)


def _egyLog(message, exc=None):
	"""Log one Egyptian step straight into NVDA's own log, then into our file.

	Deliberately written twice: if the debug file cannot be written at all, the
	line still reaches NVDA's log (NVDA menu, Tools, View log).
	"""
	try:
		if exc is not None:
			log.error(
				"الحكواتي: %s" % message,
				exc_info=(type(exc), exc, getattr(exc, "__traceback__", None)),
			)
		else:
			log.info("الحكواتي: %s" % message)
	except Exception:
		pass
	_hakaLog(message, exc, mirror=False)


def _egyDir():
	base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "nvda", "alhakawati")
	return os.path.join(base, "egyptian")


def _egyReady():
	"""True only when every piece of the pack is in place."""
	root = _egyDir()
	for name in (
		"model.onnx",
		"code",
		"phonemizer",
		"espeak",
		os.path.join("pylibs", "numpy"),
		os.path.join("pylibs", "onnxruntime"),
	):
		if not os.path.exists(os.path.join(root, name)):
			return False
	return True


def _egyUnpack(archive, root):
	"""Unpack the pack, dropping the leading folder name from the archive.

	The archive was built from a folder called egyptian/, so every member
	starts with "egyptian/". Unpacked as is, the files would land in
	root/egyptian/... where nothing looks for them.
	"""
	import tarfile

	with tarfile.open(archive, "r:gz") as tarFile:
		for member in tarFile.getmembers():
			name = (member.name or "").replace("\\", "/").lstrip("/")
			pieces = [piece for piece in name.split("/") if piece not in ("", ".")]
			if pieces and pieces[0] == "egyptian":
				pieces = pieces[1:]
			if not pieces:
				continue
			if ".." in pieces:
				_hakaLog("egyptian: skipping an unsafe member %r" % (member.name,))
				continue
			if member.issym() or member.islnk():
				_hakaLog("egyptian: skipping a link member %r" % (member.name,))
				continue
			member.name = "/".join(pieces)
			tarFile.extract(member, root, set_attrs=False)


#: One Egyptian download at a time for the whole add-on, not only for one
#: dialog: closing the voice manager while it runs must not let a second
#: download start on the same part files.
_EGY_JOB = {"active": False, "cancel": None}
_EGY_JOB_LOCK = threading.Lock()


def _egyJobStart():
	"""Reserve the one download slot, or None when it is already taken."""
	with _EGY_JOB_LOCK:
		if _EGY_JOB["active"]:
			return None
		_EGY_JOB["active"] = True
		_EGY_JOB["cancel"] = threading.Event()
		return _EGY_JOB["cancel"]


def _egyJobCancel():
	"""Ask a running download to stop at the next block."""
	with _EGY_JOB_LOCK:
		event = _EGY_JOB.get("cancel")
	if event is not None:
		event.set()


def _egyJobFinish():
	with _EGY_JOB_LOCK:
		_EGY_JOB["active"] = False
		_EGY_JOB["cancel"] = None


def _egyJobActive():
	with _EGY_JOB_LOCK:
		return bool(_EGY_JOB["active"])


class _DownloadCancelled(Exception):
	"""The user closed the voice manager while the pack was downloading."""


def _downloadPart(url, path, size, sha, index, total, done, progress, cancelled):
	"""Fetch the pack, resuming what is already on disk. Raises with the reason."""
	position = os.path.getsize(path) if os.path.isfile(path) else 0
	if position > size:
		position = 0
	while True:
		if cancelled is not None and cancelled.is_set():
			raise _DownloadCancelled()
		headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
		if position:
			headers["Range"] = "bytes=%d-" % position
		_hakaLog("egyptian: downloading part %d from byte %d (%d bytes)" % (index, position, size))
		request = urllib.request.Request(url, headers=headers)
		try:
			response = urllib.request.urlopen(request, timeout=60)
		except urllib.error.HTTPError as httpError:
			if httpError.code == 416 and position:
				# The server thinks we are already at the end: start over.
				_hakaLog("egyptian: part %d answered 416, restarting it from zero" % index)
				position = 0
				try:
					with open(path, "wb"):
						pass
				except Exception:
					pass
				continue
			raise
		with response:
			contentType = (response.headers.get("Content-Type") or "").lower()
			status = getattr(response, "status", 200)
			if "text/html" in contentType or "application/xhtml" in contentType:
				head = response.read(300).decode("utf-8", "replace").replace("\n", " ")[:160]
				_hakaLog("egyptian: the server sent a web page for part %d: %s" % (index, head))
				raise ValueError(
					"السيرفر رجّع صفحة ويب مش ملف الصوت. جرّب تاني بعد شوية"
				)
			if position and status != 206:
				# The server ignored the Range header and starts from the top.
				position = 0
			with open(path, "ab" if position else "wb") as target:
				while True:
					if cancelled is not None and cancelled.is_set():
						raise _DownloadCancelled()
					block = response.read(CHUNK)
					if not block:
						break
					if position == 0 and target.tell() == 0:
						head = block[:20].lstrip().lower()
						if head.startswith(b"<!doctype") or head.startswith(b"<html"):
							raise ValueError("درايف رجّع صفحة ويب مش الملف")
					target.write(block)
					position += len(block)
					if progress is not None and total:
						progress(min(99.0, (done + position) * 100.0 / total), "")
		break
	actual = os.path.getsize(path) if os.path.isfile(path) else 0
	if actual != size:
		raise ValueError(
			"الجزء %d نزل %d بايت بدل %d. جرّب تاني، والتنزيل هيكمّل من نفس المكان"
			% (index + 1, actual, size)
		)
	if _sha256(path) != sha:
		# A file of the right size with the wrong hash is useless and would make
		# every later attempt send Range from the end (HTTP 416). Delete it so
		# the next run starts from zero instead of being stuck for ever.
		_hakaLog("egyptian: part %d has the right size but the wrong sha256, deleting it" % index)
		try:
			os.remove(path)
		except Exception:
			_hakaLog("FAILED: egyptian: could not delete the bad part %d" % index, _sys.exc_info()[1])
		raise ValueError(
			"الجزء %d نزل تالف (البصمة مش مطابقة) واتمسح. جرّب التنزيل تاني وهينزل من الأول"
			% (index + 1)
		)


def _egyDownload(progress=None, cancelled=None):
	"""Download the pack once, verify every byte, unpack it, then never again."""
	root = _egyDir()
	os.makedirs(root, exist_ok=True)
	if _egyReady():
		_hakaLog("egyptian: the pack is already unpacked, nothing to download")
		return root
	archive = os.path.join(root, "pack.tar.gz")
	good = (
		os.path.isfile(archive)
		and os.path.getsize(archive) == EGY_PACK_SIZE
		and _sha256(archive) == EGY_ARCHIVE_SHA
	)
	if good:
		_hakaLog("egyptian: the archive is already on disk and matches")
	else:
		if os.path.isfile(archive) and os.path.getsize(archive) > EGY_PACK_SIZE:
			# A file longer than the pack is not ours: start it over.
			try:
				os.remove(archive)
			except OSError:
				pass
		_downloadPart(EGY_PACK_URL, archive, EGY_PACK_SIZE, EGY_ARCHIVE_SHA, 0, 1, 0, progress, cancelled)
	_hakaLog("egyptian: archive verified, unpacking into %s" % root)
	_egyUnpack(archive, root)
	try:
		os.remove(archive)
	except OSError:
		pass
	if not _egyReady():
		raise ValueError("الفك خلص بس الملفات مش مكتملة")
	_hakaLog("egyptian: pack ready at %s" % root)


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class _SubprocessNoWindow(object):
	"""subprocess with UTF-8 text and a hidden console window.

	espeak is a console program, so every call would otherwise flash a black
	window, and text mode would use the Windows ANSI code page, which turns
	Arabic input into an error and IPA output into rubbish.
	"""

	def __init__(self, real):
		self._real = real
		for name in ("SubprocessError", "CalledProcessError", "TimeoutExpired", "PIPE", "DEVNULL", "STDOUT"):
			if hasattr(real, name):
				setattr(self, name, getattr(real, name))

	def run(self, args, **kwargs):
		kwargs.setdefault("encoding", "utf-8")
		kwargs.setdefault("errors", "replace")
		if CREATE_NO_WINDOW:
			kwargs.setdefault("creationflags", CREATE_NO_WINDOW)
		return self._real.run(args, **kwargs)

	def __getattr__(self, name):
		return getattr(self._real, name)


class _HiddenSubprocessCall(object):
	"""One subprocess function with the console window hidden and UTF-8 text."""

	def __init__(self, original, real):
		self._original = original
		self._real = real

	def __call__(self, args, **kwargs):
		kwargs.setdefault("encoding", "utf-8")
		kwargs.setdefault("errors", "replace")
		if CREATE_NO_WINDOW:
			kwargs.setdefault("creationflags", CREATE_NO_WINDOW)
		return self._original(args, **kwargs)


#: The pack folders this session added to sys.path, so terminate() can take
#: them out again instead of leaving them behind for the next add-on.
_EGY_PATH_ENTRIES = []


def _egyPatchEspeak(module, espeakRoot=None, binary=None):
	"""Make one library module run the Windows espeak-ng.exe, in UTF-8, hidden."""
	import subprocess

	espeakRoot = espeakRoot or os.path.join(_egyDir(), "espeak")
	binary = binary or os.path.join(espeakRoot, "src", "espeak-ng.exe")

	def resolve(espeak_root=None):
		return (espeakRoot, binary)

	if hasattr(module, "resolve_espeak"):
		module.resolve_espeak = resolve
	if getattr(module, "subprocess", None) is not None:
		module.subprocess = _SubprocessNoWindow(subprocess)
		# The phonemizer reaches the engine through run(), Popen() and
		# check_output(); all three must stay hidden, so all three are wrapped.
		for name in ("run", "Popen", "check_output", "call", "check_call"):
			original = getattr(module.subprocess, name, None)
			if original is None:
				continue
			setattr(module.subprocess, name, _HiddenSubprocessCall(original, subprocess))


#: Cairene says the uvular q as a glottal stop, and the front end keeps q in a
#: few learned words (قرآن، قصة، القاهرة). Swapping the token was tried in 0.9.35
#: and the user heard it and rejected it: it sounds worse to him than the q.
#: The code is kept, switched off, so the measurement stays repeatable, but the
#: phonemes now reach the model exactly as the front end produces them.
EGY_QAF_TO_HAMZA = False


#: Egyptian post-processing of the front end's phonemes. Each rule is measured on
#: its own and can be switched off without touching the code (see NEXT-FIXES.txt).
#:   EGY_ARTICLE_G   the article before g assimilates: il-gadʕ -> ig-gadʕ. Safe.
#:   EGY_FINAL_U_TO_O  word-final u -> o (bardu -> bardo). Fixes برضه/بقه but
#:                   breaks أنتو (ʔintu), so it is off until the user's ear says.
#:   EGY_LONG_U_TO_O   uː -> oː (maktūb -> maktōb). Fixes مكتوب/مخدوم but breaks
#:                   محمود/موجود/مشغول/مشهور/معقول/مقبول/يقول/روح/بتوع. Off.
EGY_ARTICLE_G = True
EGY_FINAL_U_TO_O = False
EGY_LONG_U_TO_O = False
#: From 2021 on, a year is said without the conjunction waw: "ألفين ستة وعشرين",
#: while 2001-2020 keeps it: "ألفين وواحد". The whole waw word is removed, not
#: its vowel, and only for a year - a price such as "2030 جنيه" keeps it.
EGY_YEAR_WAW_DROP = True

#: A word that starts with a bare alef (ا) - the article, or a wasl verb such as
#: استنى/اتكلم/اتنين - has no glottal stop in Egyptian: "estanna", not
#: "ʔistanna". The front end adds the stop to every phrase-initial alef, which
#: is the MSA reading. Measured on 419 Egyptian words: 11 of them start that way
#: and every one of them lost a sound the user does not say. A word written with
#: a hamza (إيه، ألف، إيد) keeps its stop, because the text says so.
EGY_WASL_HAMZA = True

#: Put back a long vowel the front end drops (قارئات، إعدادات، الضَّالِّينَ).
#: Only words written with harakat are touched; undiacritized text never reaches
#: this rule because the letters carry no haraka to place the vowel with.
EGY_RESTORE_MADD = True

#: The front end turns a ق into a glottal stop by rule (قلب -> ʔalb). Mahmoud's
#: report on 2026-12-16: «إيقاف مؤقت» came out «إيئاف مؤئت», and a ق must stay a
#: ق in the words that are written with one. This puts the ق back where the
#: written letter is ق, word by word, using the same letter-to-phoneme alignment
#: as the madd rule. The words the front end already says with a real qaf
#: (قصة، منطق) are left exactly as they are.
EGY_KEEP_QAF = True

#: The letters and sounds the qaf rule works with.
_QAF = "\u0642"
_QAF_SOUND = "q"
_GLOTTAL_STOP = "\u0294"

#: The first sound each Arabic letter can stand for, so the qaf alignment can
#: tell a real pairing (د with d) from a slip (د with a glottal stop). Only the
#: first character of the phoneme is compared.
_LETTER_SOUNDS = {
	"\u0627": "\u0294a", "\u0628": "b", "\u062a": "t", "\u062b": "ts",
	"\u062c": "\u02613d", "\u062d": "\u0127", "\u062e": "x", "\u062f": "d",
	"\u0630": "zd", "\u0631": "r", "\u0632": "z", "\u0633": "s",
	"\u0634": "\u0283", "\u0635": "s", "\u0636": "d", "\u0637": "t",
	"\u0638": "z", "\u0639": "\u0295", "\u063a": "\u0263", "\u0641": "f",
	"\u0642": "q\u0294", "\u0643": "k", "\u0644": "l", "\u0645": "m",
	"\u0646": "n", "\u0647": "h", "\u0648": "w", "\u064a": "j",
	"\u0621": "\u0294", "\u0623": "\u0294", "\u0625": "\u0294",
	"\u0624": "\u0294", "\u0626": "\u0294", "\u0629": "th", "\u0649": "a",
}

#: The vowel the front end backs next to an emphatic consonant (ط ض ص ظ) is
#: lengthened, because the user heard the three versions and chose the long one.
#: The front end marks that vowel as ɑ, so ɑ -> ɑː is the whole rule.
EGY_EMPHATIC_LONG = True

#: A four digit number that can be a year, and the words that make it a price
#: or a quantity instead.
_YEAR_RE = re.compile(r"(?<![\d.,])(1\d{3}|2\d{3})(?![\d.,])")
_NOT_A_YEAR_UNITS = (
	"جنيه", "جنية", "جنيهات", "ريال", "دولار", "يورو", "درهم", "دينار", "قرش", "سنتيم",
	"كيلو", "متر", "سنت", "ألف", "مليون", "مليار", "تريليون", "%", "في المية",
)


def _yearWawOrdinal(text):
	"""Which standalone waw belongs to a year from 2021 on: 1 for the first, 0 none.

	The engine no longer counts waws on the text side - see _yearWawTargets and
	_dropYearWaws, which anchor each year on its own thousands word in the
	phonemes. This stays for the older measurement scripts.

	A count is what the phoneme stream could be matched against: the sentence
	can hold other waws ("أنا و من ألفين وستة وعشرين") and only the year's own
	waw is dropped.
	"""
	if not text:
		return 0
	for match in _YEAR_RE.finditer(text):
		year = int(match.group(1))
		if year < 2021:
			continue
		rest = text[match.end():].strip()
		nextWord = rest.split()[0].strip("،,.!؟؛:()") if rest else ""
		if nextWord in _NOT_A_YEAR_UNITS:
			continue
		before = text[:match.start()]
		# Standalone waws already written before this number, plus its own.
		return len(re.findall(r"(?:^|[\s،,.!?؛:])و(?:[\s،,.!?؛:]|$)", before)) + 1
	return 0

def _yearWawTargets(text):
	"""(numbers, targets): every 4-digit number in the text, and which are years.

	The phoneme stream cannot be matched against the text word by word, so the
	two sides agree on one thing only: the numbers, in the order they appear.
	The j-th thousands word in the phonemes belongs to the j-th 4-digit number
	in the text. A number from 2021 on with no unit after it is a year, and the
	waw that follows it in the phonemes is the one to drop.

	Counting waws on the text side and matching them on the phoneme side is
	what made the two disagree: "والسعر" has a w that starts a word, so the
	phonemes counted it while the text did not, and the wrong w was dropped.
	"""
	numbers = []
	targets = []
	if not text:
		return numbers, targets
	for match in _YEAR_RE.finditer(text):
		try:
			value = int(match.group(1))
		except (TypeError, ValueError):
			continue
		numbers.append(value)
		rest = text[match.end():].strip()
		nextWord = rest.split()[0].strip("،,.!؟؛:()") if rest else ""
		targets.append(value >= 2021 and nextWord not in _NOT_A_YEAR_UNITS)
	return numbers, targets


#: How long a pause after a punctuation mark may last, in ms at 100 %. The model
#: puts its own silence there, and it is longer than Egyptian speech: measured
#: 610 ms after a full stop and 121 ms after a comma before this map existed.
#: The engine only ever shortens a pause, never lengthens one.
PAUSE_TARGETS = {
	"،": 170,
	",": 170,
	"؛": 220,
	";": 220,
	":": 200,
	".": 420,
	"!": 380,
	"?": 380,
	"؟": 380,
}

#: Symbols that end a word for the rules above.
_EGY_BOUNDARIES = frozenset(("<sp>", "<bos>", "<eos>", ",", ".", "?", "!", ";", ":", "…"))


def _dropYearWaws(pairs, yearWawTargets):
	"""Remove the waw that follows each year from 2021 on.

	"ألفين وستة وعشرين" becomes "ألفين ستة وعشرين". Each year is found by its
	own thousands word, so a sentence with more than one year is handled, and a
	word like "والسعر" - whose w starts a word but is not a waw of its own - is
	never touched.
	"""
	numbers, targets = yearWawTargets or ([], [])
	if not numbers:
		return pairs
	starts = []
	index = 0
	# Every thousands word is counted, not only as many as there are numbers:
	# a written "ألف" adds one and must be seen by the guard below.
	while index + 3 < len(pairs):
		if (
			pairs[index][0] == "ʔ"
			and pairs[index + 1][0] == "a"
			and pairs[index + 2][0] == "l"
			and pairs[index + 3][0] == "f"
		):
			starts.append(index)
			index += 4
			continue
		index += 1
	if len(starts) != len(numbers):
		# A thousands word in the phonemes that is not one of the numbers - the
		# word "ألف" written out, for instance - shifts every anchor, and the
		# wrong waw would go. Nothing is dropped then.
		return pairs
	drops = []
	for numberIndex, start in enumerate(starts):
		if numberIndex >= len(targets) or not targets[numberIndex]:
			continue
		for position in range(start, len(pairs) - 2):
			# A waw that is a word of its own: w, its vowel, then a boundary.
			if (
				pairs[position][0] == "w"
				and pairs[position + 1][0] in ("u", "o", "i", "a", "e")
				and pairs[position + 2][0] in _EGY_BOUNDARIES
			):
				drops.append(position)
				break
	if not drops:
		return pairs
	for position in sorted(drops, reverse=True):
		pairs = pairs[:position] + pairs[position + 2:]
	# Two word gaps are now next to each other; one is enough.
	cleaned = []
	for pair in pairs:
		if cleaned and pair[0] == "<sp>" and cleaned[-1][0] == "<sp>":
			continue
		cleaned.append(pair)
	return cleaned


def _dropWaslHamza(pairs, text):
	"""Remove the glottal stop the front end puts on a phrase-initial bare alef.

	The words are matched one to one between the text and the phonemes, and the
	rule only fires when the two counts agree: a number or a mixed-language run
	can turn one written word into several spoken ones, and then no word is
	touched at all. Nothing else is changed - the vowel, the length and every
	other consonant stay exactly as the front end produced them.
	"""
	words = (text or "").split()
	if not words or not pairs:
		return pairs
	groups = []
	start = None
	for index, pair in enumerate(pairs):
		# A space and every punctuation mark end a word. Punctuation is not
		# opened as a word of its own: "الرسايل، والقرار" is two words, and the
		# comma between them used to glue them into one group, which made the
		# count disagree with the text and left the whole sentence alone.
		if pair[0] == "<sp>" or pair[0] in _EGY_BOUNDARIES:
			if start is not None:
				groups.append((start, index))
				start = None
		elif start is None:
			start = index
	if start is not None:
		groups.append((start, len(pairs)))
	if len(groups) != len(words):
		return pairs
	drops = []
	for (first, last), word in zip(groups, words):
		if first < last and pairs[first][0] == "<bos>":
			first += 1
		if last - first < 2:
			continue
		if not word.startswith("\u0627") or len(word) < 3:
			continue
		if pairs[first][0] != "ʔ":
			continue
		if pairs[first + 1][0] not in ("a", "aː", "i", "iː", "e", "eː", "o", "oː", "u", "uː"):
			continue
		drops.append(first)
	if not drops:
		return pairs
	dropped = set(drops)
	return [pair for index, pair in enumerate(pairs) if index not in dropped]


#: The front end drops a long vowel it cannot place. "قارئات" comes out
#: "ʔ a r ʔ aː t" with the first ا gone, "إعدادات" comes out "ʔ a ʕ d a d aː t",
#: and every word ending in ـِينَ loses its stem madd ("الضَّالِّينَ" ->
#: "d d ɑ l l iː n ɑ", heard as «الدولينا»). The letter is in the text and the
#: haraka that carries it is in the text, so the vowel is put back here, after
#: the consonant that carries it.
_HARAKA_FATHA = "\u064e"
_HARAKA_DAMMA = "\u064f"
_HARAKA_KASRA = "\u0650"
_MADD_ALEF = "\u0627"
_MADD_ALEF_MAQSURA = "\u0649"
_MADD_WAW = "\u0648"
_MADD_YA = "\u064a"
_ARABIC_LETTER_RE = re.compile(r"[\u0621-\u064A]")
_VOWEL_SYMBOLS = frozenset(("a", "aː", "ɑ", "ɑː", "i", "iː", "e", "eː", "u", "uː", "o", "oː"))
_LONG_BY_LETTER = {"\u0627": "aː", "\u0649": "aː", "\u0648": "uː", "\u064a": "iː"}


def _wordLetters(word):
	"""Each Arabic letter of a word with the haraka written before it.

	The haraka *before* the letter is what decides whether و and ي are long
	vowels (دَارَ, نُور, فِيل) or consonants (وَلَد, يَد); the haraka after it
	only marks the letter as vocalised at all.
	"""
	letters = []
	previous = ""
	for char in word:
		if _ARABIC_LETTER_RE.match(char):
			letters.append((char, previous))
			previous = ""
		elif char in (_HARAKA_FATHA, _HARAKA_DAMMA, _HARAKA_KASRA, "\u0652"):
			previous = char
	return letters


def _isMaddLetter(char, before):
	"""True when this letter carries a long vowel, not a consonant."""
	if char in (_MADD_ALEF, _MADD_ALEF_MAQSURA):
		return before in ("", _HARAKA_FATHA)
	if char == _MADD_WAW:
		return before == _HARAKA_DAMMA
	if char == _MADD_YA:
		return before == _HARAKA_KASRA
	return False


def _restoreMadd(pairs, text):
	"""Put back a long vowel the front end dropped, word by word.

	Only words written with harakat are touched, and only when the letters and
	the phonemes line up one for one (the same number of consonants). A word
	whose article merged with a sun letter, or whose letters the front end
	regrouped, fails that check and is left exactly as it came.
	"""
	if not text or not pairs:
		return pairs
	words = text.split()
	if not words:
		return pairs
	groups = []
	start = None
	for index, pair in enumerate(pairs):
		# A space and every punctuation mark end a word. Punctuation does not
		# open a word of its own: "الرسايل، والقرار" is two words, and the comma
		# used to glue them into one group, which made the count disagree with
		# the text and left the whole sentence alone.
		if pair[0] == "<sp>" or pair[0] in _EGY_BOUNDARIES:
			if start is not None:
				groups.append((start, index))
				start = None
		elif start is None:
			start = index
	if start is not None:
		groups.append((start, len(pairs)))
	if len(groups) != len(words):
		return pairs
	out = list(pairs)
	insertions = []
	replacements = []
	for (first, last), word in zip(groups, words):
		if first < last and out[first][0] == "<bos>":
			first += 1
		if last - first < 2:
			continue
		letters = _wordLetters(word)
		if not letters:
			continue
		consonants = [item for item in letters if not _isMaddLetter(*item)]
		madds = []
		seen = 0
		for char, before in letters:
			if _isMaddLetter(char, before):
				madds.append((seen, char))
			else:
				seen += 1
		positions = [
			index for index in range(first, last)
			if out[index][0] not in _VOWEL_SYMBOLS and out[index][0] not in _EGY_BOUNDARIES
		]
		if len(positions) != len(consonants):
			continue
		for consonantIndex, char in madds:
			# The madd letter follows the consonant that carries it, so the
			# vowel to lengthen belongs to the consonant before it.
			carrier = consonantIndex - 1
			if carrier < 0 or carrier >= len(positions):
				continue
			longSymbol = _LONG_BY_LETTER.get(char)
			if not longSymbol:
				continue
			after = positions[carrier] + 1
			if after >= last:
				continue
			present = out[after][0]
			if present not in _VOWEL_SYMBOLS:
				insertions.append((after, (longSymbol, 0)))
				continue
			# A short vowel where the text has a long one: lengthen it, but only
			# when it is the same vowel. A different vowel is left alone.
			pairsToLong = {"a": "aː", "ɑ": "ɑː", "i": "iː", "u": "uː", "e": "eː", "o": "oː"}
			if pairsToLong.get(present) == longSymbol or (present == "ɑ" and longSymbol == "aː"):
				replacements.append((after, (longSymbol if present != "ɑ" else "ɑː", out[after][1])))
	if not insertions and not replacements:
		return pairs
	for position, pair in sorted(replacements, reverse=True):
		out[position] = pair
	for position, pair in sorted(insertions, reverse=True):
		out.insert(position, pair)
	return out


def _qafAlignment(letters, symbols):
	"""Which written letter goes with which consonant phoneme.

	The front end does not emit one consonant per written letter: a و or ي
	written as a long vowel (حقوق، تطبيق) produces no consonant at all, a ة at
	the end of a word produces a vowel, and a doubled consonant (مؤقت) produces
	one sound more than it has letters. So the letters that can go either way
	are optional, a consonant may be left over, and a small dynamic program
	finds the cheapest way to line them up. Pairing a ق with a sound that is
	not a qaf or a glottal stop costs more, so the cheap path keeps a ق on the
	sound it really belongs to.

	``letters`` is the (letter, haraka-before) list, ``symbols`` the consonant
	phonemes of the word. Returns a list of (letterIndex, phonemeIndex) pairs.
	"""
	count = len(symbols)
	free = _MADD_ALEF + _MADD_ALEF_MAQSURA + _MADD_WAW + _MADD_YA + "\u0629"
	#: A bare hamza on an alef is usually a wasl stop that the front end drops
	#: (اقرأ), but it can also be a real sound (أقلام). Skipping it costs one,
	#: so it is skipped only when nothing cheaper lines the word up.
	cheap = "\u0623"
	total = len(letters)
	big = 10 ** 6
	cost = [[big] * (count + 1) for _ in range(total + 1)]
	back = [[None] * (count + 1) for _ in range(total + 1)]
	cost[0][0] = 0
	for i in range(total):
		char = letters[i][0]
		skipLetter = 0 if char in free else (1 if char in cheap else big)
		for j in range(count + 1):
			here = cost[i][j]
			if here >= big:
				continue
			if here + skipLetter < cost[i + 1][j]:
				cost[i + 1][j] = here + skipLetter
				back[i + 1][j] = (i, j, "letter")
			if j < count:
				allowed = _LETTER_SOUNDS.get(char, "")
				penalty = 0 if (not allowed or symbols[j][0] in allowed) else 2
				if here + penalty < cost[i + 1][j + 1]:
					cost[i + 1][j + 1] = here + penalty
					back[i + 1][j + 1] = (i, j, "pair")
			if j < count and here + 1 < cost[i][j + 1]:
				# a consonant with no letter of its own (a doubled one)
				cost[i][j + 1] = here + 1
				back[i][j + 1] = (i, j, "phoneme")
	if cost[total][count] >= big:
		return []
	pairs = []
	i, j = total, count
	while (i, j) != (0, 0):
		step = back[i][j]
		if step is None:
			return []
		pi, pj, kind = step
		if kind == "pair":
			pairs.append((pi, pj))
		i, j = pi, pj
	pairs.reverse()
	return pairs

def _restoreQaf(pairs, text):
	"""Put a ق back where the front end said a glottal stop instead.

	Mahmoud's report on 2026-12-16: «إيقاف مؤقت» came out «إيئاف مؤئت», and a ق
	must stay a ق in the words that are written with one. Only a ʔ standing
	where the text has a ق is changed, so a real hamza (أحمد، سؤال، رأس) is
	never touched, and a word the front end already says with a qaf (قصة،
	منطق) is left exactly as it came.
	"""
	if not text or not pairs:
		return pairs
	words = text.split()
	if not words:
		return pairs
	groups = []
	start = None
	for index, pair in enumerate(pairs):
		if pair[0] == "<sp>" or pair[0] in _EGY_BOUNDARIES:
			if start is not None:
				groups.append((start, index))
				start = None
		elif start is None:
			start = index
	if start is not None:
		groups.append((start, len(pairs)))
	if len(groups) != len(words):
		return pairs
	out = list(pairs)
	changed = 0
	for (first, last), word in zip(groups, words):
		if first < last and out[first][0] == "<bos>":
			first += 1
		letters = _wordLetters(word)
		if not letters or not any(char == _QAF for char, _before in letters):
			continue
		positions = [
			index for index in range(first, last)
			if out[index][0] not in _VOWEL_SYMBOLS and out[index][0] not in _EGY_BOUNDARIES
		]
		if not positions:
			continue
		before = [out[index][0] for index in positions]
		alignment = _qafAlignment(letters, before)
		matched = {phonemeIndex: letterIndex for letterIndex, phonemeIndex in alignment}
		for letterIndex, phonemeIndex in alignment:
			if letters[letterIndex][0] != _QAF:
				continue
			index = positions[phonemeIndex]
			if out[index][0] == _GLOTTAL_STOP:
				out[index] = ("q", out[index][1])
				changed += 1
		# A doubled ق (مؤقت، حقّ) comes out of the front end as two glottal
		# stops with only one letter to line up against. The leftover stop next
		# to a qaf belongs to the same letter, so it becomes the second half of
		# the geminate instead of staying a hamza.
		for phonemeIndex in range(len(positions)):
			if phonemeIndex in matched:
				continue
			index = positions[phonemeIndex]
			if out[index][0] != _GLOTTAL_STOP:
				continue
			neighbour = None
			for side in (phonemeIndex - 1, phonemeIndex + 1):
				if side in matched and letters[matched[side]][0] == _QAF:
					neighbour = side
					break
			if neighbour is not None and out[positions[neighbour]][0] == _QAF_SOUND:
				out[index] = ("q", out[index][1])
				changed += 1
		# A doubled ق can leave two glottal stops in a row with one letter to
		# line up against (مؤقت). A run of two stops in a word written with a
		# ق is that letter said twice, so the whole run becomes a qaf.
		if any(char == _QAF for char, _before in letters):
			def flush(spots):
				# A run of two or more touching stops is one doubled letter.
				if len(spots) > 1:
					for spot in spots:
						out[spot] = ("q", out[spot][1])
					return len(spots)
				return 0

			run = []
			for spot, index in enumerate(positions + [None]):
				if index is not None and before[spot] == _GLOTTAL_STOP:
					if run and index == run[-1] + 1:
						run.append(index)
					else:
						changed += flush(run)
						run = [index]
					continue
				changed += flush(run)
				run = []
	if changed:
		_hakaLog("egyptian: %d qaf put back" % changed, mirror=False)
	return out

def _egyptianise(pairs, dropYearWaw=False, emphaticLong=None, yearWawTargets=None):
	"""Apply the Egyptian rules to (symbol, stress) pairs. Returns new pairs."""
	out = []
	if dropYearWaw and yearWawTargets:
		pairs = _dropYearWaws(pairs, yearWawTargets)
	index = 0
	count = len(pairs)
	while index < count:
		symbol, stress = pairs[index]
		if (
			EGY_ARTICLE_G
			and symbol == "ʔ"
			and index + 3 < count
			and pairs[index + 1][0] == "i"
			and pairs[index + 2][0] == "l"
			and pairs[index + 3][0] == "ɡ"
		):
			# il-g... -> ig-g...: the l becomes a second g.
			out.append(("i", pairs[index + 1][1]))
			out.append(("ɡ", pairs[index + 2][1]))
			out.append(("ɡ", pairs[index + 3][1]))
			index += 4
			continue
		if emphaticLong and symbol == "ɑ":
			symbol = "ɑː"
		if EGY_LONG_U_TO_O and symbol == "uː":
			symbol = "oː"
		if EGY_FINAL_U_TO_O and symbol == "u":
			after = pairs[index + 1][0] if index + 1 < count else "<eos>"
			if after in _EGY_BOUNDARIES:
				symbol = "o"
		out.append((symbol, stress))
		index += 1
	return out


class EgyptianEngine(object):
	"""Speaks Arabic through the Egyptian ONNX pack. One shared instance."""

	kind = "egyptian"
	sampleRate = 24000

	def __init__(self):
		self._lock = threading.Lock()
		self._session = None
		self._phonemize = None
		self._numpy = None
		self._cache = {}
		self._cacheLimit = 300
		self._cacheBytes = 0
		self._cacheByteLimit = 20 * 1024 * 1024
		self._speed = 1.0
		self.lastError = ""
		self._qafId = None
		self._hamzaId = None
		self._symbolToId = None
		#: Lengthen the vowel next to an emphatic consonant. The driver sets it
		#: from the NVDA setting; the default matches the user's choice.
		self.emphaticLong = True
		#: Drop the glottal stop on a word that starts with a bare alef. Same
		#: shape as the setting above: the driver owns the value.
		self.waslHamza = EGY_WASL_HAMZA

	@property
	def lengthScale(self):
		return 1.0 / self._speed if self._speed else 1.0

	@lengthScale.setter
	def lengthScale(self, value):
		"""How much to stretch the finished audio: 1.0 is the model's own speed.

		The model itself always runs at speed 1.0, because speeding it up inside
		the model damages the pronunciation. The stretch happens afterwards.
		"""
		try:
			value = float(value)
		except (TypeError, ValueError):
			return
		self._speed = max(0.5, min(3.0, 1.0 / value if value else 1.0))

	def load(self):
		"""Import the pack once. Raises when a piece is missing."""
		with self._lock:
			if self._session is not None:
				return
			root = _egyDir()
			code = os.path.join(root, "code")
			pylibs = os.path.join(root, "pylibs")
			espeakRoot = os.path.join(root, "espeak")
			for path in (pylibs, code):
				if os.path.isdir(path) and path not in sys.path:
					# Appended, not prepended: the pack must never shadow NVDA's
					# own modules, and terminate() removes these entries again.
					sys.path.append(path)
					_EGY_PATH_ENTRIES.append(path)
			os.environ["ARZ_ESPEAK_ROOT"] = espeakRoot
			os.environ["DIZIONE_DATA"] = os.path.join(root, "phonemizer")
			binaryName = "espeak-ng.exe" if os.name == "nt" else "espeak-ng"
			binary = os.path.join(espeakRoot, "src", binaryName)
			_egyLog("egyptian: espeak binary %s exists=%s" % (binary, os.path.isfile(binary)))
			if not os.path.isfile(binary):
				raise RuntimeError("ملف espeak مش موجود في الشحنة")
			# The front end is patched BEFORE anything imports the pipeline, because
			# pipeline.py does "from .phonemize import resolve_espeak" and would
			# otherwise keep the original function for good.
			import arz_frontend.phonemize as _ph
			_egyPatchEspeak(_ph, espeakRoot, binary)
			_egyLog("egyptian: importing onnxruntime")
			import numpy
			import onnxruntime as ort
			_egyLog("egyptian: onnxruntime %s, numpy %s" % (ort.__version__, numpy.__version__))
			import arz_frontend
			for extra in ("pipeline", "lexicon"):
				module = getattr(arz_frontend, extra, None)
				if module is not None:
					_egyPatchEspeak(module, espeakRoot, binary)
			# tiny_voca/__init__.py imports .model, which imports torch. The ONNX path
			# never uses torch, so the package is stubbed with its own __path__: the
			# real __init__ never runs, and its submodules still import normally.
			if "tiny_voca" not in sys.modules:
				package = types.ModuleType("tiny_voca")
				package.__path__ = [os.path.join(code, "tiny_voca")]
				sys.modules["tiny_voca"] = package
				_egyLog("egyptian: stubbed tiny_voca so its __init__ never imports torch")
			from tiny_voca.text import SYMBOL_TO_ID, phonemize
			_egyLog("egyptian: phonemizer imported")
			options = ort.SessionOptions()
			options.intra_op_num_threads = 4
			started = time.time()
			self._session = ort.InferenceSession(
				os.path.join(root, "model.onnx"),
				options,
				providers=["CPUExecutionProvider"],
			)
			self._phonemize = phonemize
			self._numpy = numpy
			# The two tokens the Cairene swap needs, looked up once.
			self._symbolToId = SYMBOL_TO_ID
			self._qafId = SYMBOL_TO_ID.get("q")
			self._hamzaId = SYMBOL_TO_ID.get("ʔ")
			_egyLog("egyptian: model loaded in %.0f ms" % ((time.time() - started) * 1000.0))

	def synthesizeStretched(self, text, voiceIndex=0):
		"""The voice at the speed the user chose: the model's audio, then stretched.

		The cache keeps the model's own audio, so changing the speed never costs a
		second synthesis and never changes the words.
		"""
		pcm = self.synthesize(text, voiceIndex)
		if not pcm:
			return pcm
		return self._stretch(pcm, self._speed)

	def _stretch(self, pcm, speed):
		"""WSOLA: change the length without changing the pitch. Never raises."""
		try:
			numpy = self._numpy
			speed = float(speed)
			if numpy is None or not pcm:
				return pcm
			if speed <= 0 or abs(speed - 1.0) < 0.02:
				return pcm
			samples = numpy.frombuffer(pcm, dtype=numpy.int16).astype(numpy.float32)
			if samples.size < 720:
				return pcm
			rate = self.sampleRate
			frame = int(0.040 * rate)
			hopOut = frame // 2
			hopIn = max(1, int(round(hopOut * speed)))
			tol = int(0.012 * rate)
			window = numpy.hanning(frame).astype(numpy.float32)
			outLen = int(samples.size / speed) + frame + hopOut
			out = numpy.zeros(outLen, dtype=numpy.float32)
			norm = numpy.zeros(outLen, dtype=numpy.float32)
			pos = 0
			o = 0
			tail = None
			while pos + frame + tol < samples.size and o + frame < outLen:
				if tail is not None:
					# Read from where the waveform still matches the sound just
					# written, so the joins do not click and the pitch holds.
					lo = max(0, pos - tol)
					hi = min(samples.size - hopOut, pos + tol)
					if hi > lo:
						scores = numpy.correlate(samples[lo:hi + hopOut], tail, mode="valid")
						pos = lo + int(numpy.argmax(scores))
				segment = samples[pos:pos + frame]
				if segment.size < frame:
					# The read position ran past the end of the audio: pad with
					# silence instead of failing, so the phrase still plays at
					# the requested speed.
					segment = numpy.pad(segment, (0, frame - segment.size))
				out[o:o + frame] += segment * window
				norm[o:o + frame] += window
				tail = samples[pos + hopOut:pos + frame]
				pos += hopIn
				o += hopOut
			written = min(o + frame, outLen)
			if written <= 0:
				return pcm
			head = out[:written]
			level = norm[:written]
			mask = level > 1e-3
			head[mask] /= level[mask]
			stretched = numpy.clip(head, -32768.0, 32767.0).astype(numpy.int16)
			_hakaLog(
				"egyptian: stretched x%.2f, %.2f s -> %.2f s" % (
					speed,
					samples.size / float(rate),
					stretched.size / float(rate),
				),
				mirror=False,
			)
			return stretched.tobytes()
		except Exception:
			_hakaLog("FAILED: stretch: could not stretch the audio", _sys.exc_info()[1])
			return pcm

	def _applyPauseMap(self, pcm, symbols, durations):
		"""Shorten the silences the model leaves after punctuation. Never lengthens.

		The model reports how long each symbol lasts, so the silence that belongs
		to a full stop can be found: the quiet run around that symbol's own span is
		measured on the audio itself and cut in its middle, so no word is touched
		and a comma keeps its own, shorter pause.
		"""
		try:
			numpy = self._numpy
			units = numpy.array(durations).ravel()
			total = float(units.sum())
			samples = len(pcm) // 2
			scale = float(getattr(self, "pauseScale", 1.0) or 0.0)
			if total <= 0 or samples <= 0 or scale <= 0:
				return pcm
			wave = numpy.frombuffer(pcm, dtype=numpy.int16)
			peak = float(numpy.abs(wave).max()) or 1.0
			quiet = numpy.abs(wave) < max(300.0, peak * 0.01)
			perUnit = samples / total
			rate = float(self.sampleRate)
			cuts = []
			position = 0.0
			for symbol, length in zip(symbols, units):
				target = PAUSE_TARGETS.get(symbol)
				if target is not None and length > 0:
					allowed = int(round(target * scale / 1000.0 * rate))
					start = int(round(position * perUnit))
					end = min(samples, max(start + 1, int(round((position + float(length)) * perUnit))))
					if end > start and quiet[start:end].all():
						# the whole pause this mark owns, not only the mark's own span
						while start > 0 and quiet[start - 1]:
							start -= 1
						while end < samples and quiet[end]:
							end += 1
						runLength = end - start
						if runLength > allowed:
							excess = runLength - allowed
							cuts.append((start + (runLength - excess) // 2, excess))
				position += float(length)
			if not cuts:
				return pcm
			keep = bytearray(pcm)
			for start, count in reversed(cuts):
				begin = max(0, start) * 2
				end = min(len(keep), (max(0, start) + count) * 2)
				if end > begin:
					del keep[begin:end]
			removed = sum(count for _, count in cuts)
			_hakaLog(
				"egyptian: pause map removed %.0f ms over %d mark(s), scale %.0f%%"
				% (removed / rate * 1000.0, len(cuts), scale * 100.0),
				mirror=False,
			)
			return bytes(keep)
		except Exception:
			_hakaLog("FAILED: egyptian: the pause map", _sys.exc_info()[1])
			return pcm

	def synthesize(self, text, voiceIndex=0):
		"""Raw 16-bit mono PCM at 24000 Hz for one sentence."""
		text = (text or "").strip()
		if not text:
			return b""
		key = (
			text,
			int(voiceIndex),
			bool(getattr(self, "emphaticLong", True)),
			bool(getattr(self, "waslHamza", EGY_WASL_HAMZA)),
			round(float(getattr(self, "pauseScale", 1.0) or 0.0), 2),
		)
		cached = self._cache.get(key)
		if cached:
			return cached
		started = time.time()
		try:
			self.load()
			with self._lock:
				phones = self._phonemize(text)
				pairs = list(zip(phones.symbols, phones.stress))
				if getattr(self, "waslHamza", EGY_WASL_HAMZA):
					before = len(pairs)
					pairs = _dropWaslHamza(pairs, text)
					if len(pairs) != before:
						_hakaLog(
							"egyptian: %d wasl glottal stop(s) dropped" % (before - len(pairs)),
							mirror=False,
						)
				if getattr(self, "keepQaf", EGY_KEEP_QAF):
					pairs = _restoreQaf(pairs, text)
				if getattr(self, "restoreMadd", EGY_RESTORE_MADD):
					before = len(pairs)
					pairs = _restoreMadd(pairs, text)
					if len(pairs) != before:
						_hakaLog(
							"egyptian: %d long vowel(s) put back" % (len(pairs) - before),
							mirror=False,
						)
				emphaticLong = getattr(self, "emphaticLong", EGY_EMPHATIC_LONG)
				yearTargets = _yearWawTargets(text) if EGY_YEAR_WAW_DROP else ([], [])
				dropWaw = any(yearTargets[1])
				emphaticLong = EGY_EMPHATIC_LONG if emphaticLong is None else emphaticLong
				if EGY_ARTICLE_G or EGY_FINAL_U_TO_O or EGY_LONG_U_TO_O or dropWaw or emphaticLong:
					pairs = _egyptianise(
						pairs,
						dropYearWaw=dropWaw,
						emphaticLong=emphaticLong,
						yearWawTargets=yearTargets,
					)
					changed = sum(1 for (a, _), b in zip(zip(phones.symbols, phones.stress), pairs) if a != b[0])
					if changed:
						_hakaLog("egyptian: %d token(s) changed by the Egyptian rules" % changed, mirror=False)
				table = self._symbolToId or {}
				ids = tuple(table.get(symbol, table.get("<unk>", 0)) for symbol, _ in pairs)
				stress = tuple(stress for _, stress in pairs)
				if (
					EGY_QAF_TO_HAMZA
					and self._qafId is not None
					and self._hamzaId is not None
					and self._qafId in ids
				):
					swapped = sum(1 for token in ids if token == self._qafId)
					ids = tuple(self._hamzaId if token == self._qafId else token for token in ids)
					_hakaLog(
						"egyptian: %d qaf token(s) said as a glottal stop (Cairene)" % swapped,
						mirror=False,
					)
				numpy = self._numpy
				feeds = {
					"tokens": numpy.array([ids], dtype=numpy.int64),
					"stress": numpy.array([stress], dtype=numpy.int64),
					"voice": numpy.array([int(voiceIndex)], dtype=numpy.int64),
					# Always the model's natural speed: it is stretched after
					# synthesis, which keeps the pronunciation clean.
					"speed": numpy.array([1.0], dtype=numpy.float32),
				}
				audio, durations = self._session.run(None, feeds)
			samples = audio[0]
			peak = float(abs(samples).max()) or 1.0
			if peak > 0.99:
				samples = samples * (0.99 / peak)
			pcm = (samples * 32767.0).astype("int16").tobytes()
			pcm = self._applyPauseMap(pcm, [symbol for symbol, _ in pairs], durations)
			# Keep the cache under a byte budget, not a count: 300 phrases of
			# audio can reach 200 MB of memory. The oldest entry goes first.
			self._cache[key] = pcm
			self._cacheBytes += len(pcm)
			while self._cache and (
				self._cacheBytes > self._cacheByteLimit or len(self._cache) > self._cacheLimit
			):
				oldest = next(iter(self._cache))
				self._cacheBytes -= len(self._cache.pop(oldest))
			# Per phrase timing goes to our own file only, not to NVDA's log.
			_hakaLog(
				"egyptian: %.0f ms, %.2f s of audio, %d chars" % (
					(time.time() - started) * 1000.0,
					audio.shape[1] / float(self.sampleRate),
					len(text),
				),
				mirror=False,
			)
			return pcm
		except Exception:
			self.lastError = str(_sys.exc_info()[1])
			_egyLog("egyptian: synthesis failed", _sys.exc_info()[1])
			return b""

	def speakSample(self, text=None, voiceIndex=0):
		"""Play one sample through a player of its own (the manager's button)."""
		pcm = self.synthesize(text or EGY_SAMPLE, voiceIndex)
		if not pcm:
			raise RuntimeError(self.lastError or "no audio")
		player = nvwave.WavePlayer(
			channels=1,
			samplesPerSec=self.sampleRate,
			bitsPerSample=16,
			outputDevice=config.conf["audio"]["outputDevice"],
			wantDucking=False,
		)
		try:
			player.feed(pcm)
			player.idle()
		finally:
			try:
				player.close()
			except Exception:
				pass


class EgyptianVoice(object):
	"""One speaker of the Egyptian model, shaped like the piper engines."""

	kind = "egyptian"
	sampleRate = 24000

	def __init__(self, engine, voiceIndex, voiceId):
		self._engine = engine
		self.voiceIndex = int(voiceIndex)
		self.voiceId = voiceId

	@property
	def lengthScale(self):
		return self._engine.lengthScale

	@lengthScale.setter
	def lengthScale(self, value):
		self._engine.lengthScale = value

	@property
	def emphaticLong(self):
		return getattr(self._engine, "emphaticLong", True)

	@emphaticLong.setter
	def emphaticLong(self, value):
		self._engine.emphaticLong = bool(value)

	@property
	def waslHamza(self):
		return getattr(self._engine, "waslHamza", EGY_WASL_HAMZA)

	@waslHamza.setter
	def waslHamza(self, value):
		self._engine.waslHamza = bool(value)

	@property
	def pauseScale(self):
		return getattr(self._engine, "pauseScale", 1.0)

	@pauseScale.setter
	def pauseScale(self, value):
		self._engine.pauseScale = float(value)

	@property
	def lastError(self):
		return self._engine.lastError

	def load(self):
		self._engine.load()

	def synthesize(self, text):
		return self._engine.synthesize(text, self.voiceIndex)

	def synthesizeStretched(self, text):
		"""The model's own audio, stretched to the speed the user chose."""
		return self._engine.synthesizeStretched(text, self.voiceIndex)

	def speakSample(self, text=None):
		self._engine.speakSample(text, self.voiceIndex)


_egyEngine = None
_egyEngineLock = threading.Lock()
_egyVoices = {}


def getEgyptianEngine(voiceIndex=0):
	"""The shared engine wrapped for one speaker, so the 27 MB model loads once."""
	global _egyEngine
	with _egyEngineLock:
		if _egyEngine is None:
			_egyEngine = EgyptianEngine()
		key = int(voiceIndex)
		if key not in _egyVoices:
			_egyVoices[key] = EgyptianVoice(_egyEngine, key, key)
		return _egyVoices[key]


def _egySpeak(text=EGY_SAMPLE, voiceIndex=0):
	"""Play the Egyptian sample, used by the listen button in the voice manager."""
	getEgyptianEngine(voiceIndex).speakSample(text)


# ----- the emoji filter -----
#
# NVDA turns every symbol into words before the text reaches a synthesizer:
# speech.speak() runs the speech filters, then processText() calls
# characterProcessing.processSpeechSymbols(), which turns one crying face into
# "وجه يبكي بكاءً مرتفعاً". Removing the emoji inside the driver happens too
# late, because by then they are already words. speech.extensions.
# filter_speechSequence is the one hook that runs before that conversion, so
# the emoji are dropped there, and only while الحكواتي is the active voice.

_emojiFilterRegistered = False
_lastEmojiLog = [0.0]


def _stripEmojiFromSequence(speechSequence):
	"""Drop emoji from a speech sequence before NVDA can name them."""
	try:
		from synthDriverHandler import getSynth

		synth = getSynth()
	except Exception:
		# No synthesizer yet, or an NVDA without getSynth: change nothing.
		return speechSequence
	if getattr(synth, "name", "") != "piperArabic" or piperArabic is None:
		# Another voice is speaking: it keeps NVDA's own behaviour.
		return speechSequence
	cleaned = []
	removed = 0
	for item in speechSequence:
		if not isinstance(item, str):
			cleaned.append(item)
			continue
		stripped = piperArabic._stripEmoji(item, quiet=True)
		if stripped != item:
			removed += len(item) - len(stripped)
			if not stripped:
				# Nothing left to say in this piece.
				continue
		cleaned.append(stripped)
	if not removed:
		return speechSequence
	now = _time.time()
	if now - _lastEmojiLog[0] > 2.0:
		_lastEmojiLog[0] = now
		_hakaLog("filter: dropped %d emoji before NVDA could name them" % removed)
	return cleaned


def _registerEmojiFilter():
	"""Hook the emoji filter, once. Returns False when this NVDA has no hook."""
	global _emojiFilterRegistered
	if _emojiFilterRegistered:
		return True
	try:
		from speech.extensions import filter_speechSequence

		filter_speechSequence.register(_stripEmojiFromSequence)
	except Exception:
		_hakaLog(
			"filter: this NVDA has no speech filter hook, so emoji names will still be read",
			_sys.exc_info()[1],
		)
		return False
	_emojiFilterRegistered = True
	_hakaLog("filter: registered the emoji filter on NVDA's speech sequence")
	return True


def _unregisterEmojiFilter():
	global _emojiFilterRegistered
	if not _emojiFilterRegistered:
		return
	try:
		from speech.extensions import filter_speechSequence

		filter_speechSequence.unregister(_stripEmojiFromSequence)
		_hakaLog("filter: the emoji filter was removed")
	except Exception:
		_hakaLog("FAILED: could not remove the emoji filter", _sys.exc_info()[1])
	_emojiFilterRegistered = False


# ----- the pronunciation dictionary -----
#
# A word and how the user wants it said. Stored as JSON in the add-on's data
# folder. The synthesizer driver reads the same file on its own, so the two
# sides never import each other.


def dictionaryPath():
	base = _os.path.join(_os.environ.get("APPDATA") or _os.path.expanduser("~"), "nvda", "alhakawati")
	return _os.path.join(base, "dictionary.json")


#: Words the voice gets wrong on its own, with a spelling it says better. Only
#: words measured against the front end go in here, never guesses. The list is
#: added once: the file is marked, so a word the user deletes stays deleted.
BUILTIN_WORDS = (
	# بقه comes out "b a ʔ ʔ u" - a doubled glottal stop from the front end and a
	# final -u. بقى gives "b a ʔ a".
	("بقه", "بقى"),
	# برضه comes out "b ɑ r d u": the emphatic ض backs and lengthens the vowel and
	# the final و is -u. بردو gives "b a r d u"; the -o itself would need a
	# phoneme rule, and no spelling of the word makes the front end say it.
	("برضه", "بردو"),
	# موبايل comes out "m o b a j l": the long a and the i before the l are both
	# missing. One extra alef gives "m u b aː j i l" - measured against
	# "m o b aː j i l", two sounds wrong instead of one.
	("موبايل", "موباايل"),
	# واتساب comes out "w a t s a b" with a short a. One extra alef gives
	# "w a t s aː b", which is the word exactly.
	("واتساب", "وااتساب"),
	# --- seed 3: measured one word at a time, /tmp/dict_probe.py ---
	# مجلد is "m i ɡ a l l i d". The sukun on the ل stops the extra vowel:
	# "m a ɡ l a d".
	("مجلد", "مَجْلَد"),
	# تصفح is "t e s f ɑ ħ", one flat syllable. The shadda gives
	# "t e s ɑ f f ɑ ħ".
	("تصفح", "تصفّح"),
	# ذ is read as d by the front end: ذهب is "d a h a b". The ز spelling is
	# "z a h a b". Only whole words are replaced, so الذهب and ذهبت are untouched.
	("ذهب", "زهب"),
	# ذكر is "d a k a r"; زِكْر is "z i k r".
	("ذكر", "زِكْر"),
	# هذا is "h aː z aː". هزا is "h a z aː" - both alefs long, but no long a in
	# the middle, which is the Egyptian word.
	("هذا", "هزا"),
	# العالمين loses the madd of the article. The written harakat keep it:
	# "i l ʕ aː l a m iː n a".
	("العالمين", "الْعَالَمِينَ"),
	# نوافذ is "n i w aː f i z"; the harakat give "n a w aː f i z".
	("نوافذ", "نَوَافِذ"),
	# لصق is "l ɑ s s ɑ ʔ" with a doubled s and a vowel at the end. A sukun on
	# the ص gives "l ɑ s ʔ".
	("لصق", "لَصْق"),
	# The hamza on a nabra: bare قارئ is "ʔ aː r i" and loses the final stop,
	# bare قارئات is "ʔ aː r ʔ aː t" and loses the i. The written harakat give
	# "ʔ aː r i ʔ" and "ʔ aː r i ʔ aː t". Mahmoud spelled قارئات out himself.
	("قارئ", "قَارِئ"),
	("قارئات", "قَارِئَات"),
	# The same missing long vowels, in words with a hamza that are said all day.
	("رئيسية", "رَئِيسِيَّة"),   # r a ʔ i s i j j a -> r a ʔ iː s iː j a
	("مسؤولية", "مَسْؤُولِيَّة"),  # m a s ʔ u l i j j a -> m a s ʔ uː l iː j a
	# مؤقت with the qaf rule gives "m u ʔ a q q a t" - the qaf is right but the
	# last vowel is a. Mahmoud asked for m u ʔ a q q i t; the written kasra on
	# the ق gives exactly that.
	("مؤقت", "مُؤقِّت"),
	("مؤقتًا", "مُؤَقِّتًا"),
)

#: Bumped when the built-in list changes. The file remembers every built-in
#: word it has been offered, so a word added later still reaches a dictionary
#: that was seeded before it existed, and a word the user deleted stays gone.
BUILTIN_SEED = 7

#: Built-in words that were shipped once and must be taken back out. 0.9.54
#: spelled a ق as ء to force a glottal stop (قرار -> ئرار); Mahmoud heard it and
#: said Egyptians say قرار, قانون, قراءة, قاهرة with the real qaf, and the engine
#: was already right. An entry is removed only when it still carries exactly the
#: replacement this list names, so a word the user edited themselves stays.
RETIRED_BUILTIN_WORDS = (
	("قرار", "ئرار"),
	("قانون", "ئانون"),
	("واقع", "وائع"),
	("الواقع", "الوائع"),
	("قيد", "قيدْ"),
	("قراءة", "ئراءة"),
	# 0.9.54 also carried these two, and both made a word worse. منطق was
	# "m ɑ n t e q" from the engine; the entry made it "m ɑ n t ɑ q". بيئات moved
	# one vowel and was not worth a word of its own.
	("منطق", "منطقْ"),
	("بيئات", "بِيئَات"),
)

#: The words the first seed shipped. A dictionary written by an older version
#: has no record of what it was offered, so these count as offered: a word the
#: user deleted back then is not pushed back in by the update.
LEGACY_BUILTIN_WORDS = ("بقه", "برضه")


def seedBuiltinWords():
	"""Add the built-in words this dictionary has never been offered. Never overwrites.

	Every built-in word is remembered by name once it has been offered, so a
	word added to the list in a later version still arrives, while a word the
	user deleted is never pushed back in.
	"""
	path = dictionaryPath()
	try:
		with open(path, "r", encoding="utf-8") as handle:
			data = json.load(handle)
		if not isinstance(data, dict):
			data = {}
	except FileNotFoundError:
		data = {}
	except Exception:
		_hakaLog("FAILED: dictionary: %s is not readable, not seeding it" % path, _sys.exc_info()[1])
		return False
	entries = data.get("words")
	if not isinstance(entries, list):
		entries = []
	have = set()
	for entry in entries:
		if isinstance(entry, dict):
			source = str(entry.get("from") or "").strip()
			if source:
				have.add(source)
	offered = data.get("builtin_words")
	if not isinstance(offered, list):
		offered = []
		try:
			if int(data.get("builtin") or 0) >= 1:
				offered = list(LEGACY_BUILTIN_WORDS)
		except (TypeError, ValueError):
			pass
	offered = [str(word) for word in offered]
	retired = 0
	for source, target in RETIRED_BUILTIN_WORDS:
		keep = []
		for entry in entries:
			if (isinstance(entry, dict)
					and str(entry.get("from") or "").strip() == source
					and entry.get("to") == target):
				retired += 1
				continue
			keep.append(entry)
		entries = keep
		have.discard(source)
		if source in offered:
			offered.remove(source)
	added = 0
	for word, replacement in BUILTIN_WORDS:
		if word in have:
			# The user already has this word: their version wins.
			if word not in offered:
				offered.append(word)
			continue
		if word in offered:
			# Offered before and deleted since: the user's choice stands.
			continue
		entries.append({"from": word, "to": replacement})
		have.add(word)
		offered.append(word)
		added += 1
	changed = (added > 0 or retired > 0
		or data.get("builtin_words") != offered or data.get("builtin") != BUILTIN_SEED)
	if not changed:
		return False
	data["words"] = entries
	data["builtin"] = BUILTIN_SEED
	data["builtin_words"] = offered
	data.setdefault("version", 1)
	try:
		_os.makedirs(_os.path.dirname(path), exist_ok=True)
		temporary = path + ".tmp"
		with open(temporary, "w", encoding="utf-8") as handle:
			json.dump(data, handle, ensure_ascii=False, indent=1)
		_os.replace(temporary, path)
	except Exception:
		_hakaLog("FAILED: dictionary: could not seed %s" % path, _sys.exc_info()[1])
		return False
	_hakaLog("dictionary: %d built-in word(s) added, %d retired" % (added, retired))
	return changed


def loadDictionaryEntries():
	"""The saved rules, in the order the user added them. Never raises."""
	path = dictionaryPath()
	try:
		with open(path, "r", encoding="utf-8") as handle:
			data = json.load(handle)
	except FileNotFoundError:
		return []
	except Exception:
		_hakaLog("FAILED: dictionary: %s is not readable, starting with an empty list" % path, _sys.exc_info()[1])
		return []
	entries = []
	seen = set()
	duplicates = 0
	try:
		for entry in data.get("words") or []:
			if isinstance(entry, dict):
				source = str(entry.get("from") or "").strip()
				target = entry.get("to")
				if source and isinstance(target, str):
					if source in seen:
						# The file can hold the same word twice (two saves, an
						# import over an existing entry): show it once, keep the
						# first, and say how many were skipped.
						duplicates += 1
						continue
					seen.add(source)
					entries.append({"from": source, "to": target})
		if duplicates:
			_hakaLog("dictionary: %d duplicate word(s) skipped in %s" % (duplicates, path))
	except Exception:
		_hakaLog("FAILED: dictionary: unexpected content in %s" % path, _sys.exc_info()[1])
	return entries


def saveDictionaryEntries(entries):
	"""Write the whole dictionary. Returns True when it landed."""
	path = dictionaryPath()
	try:
		_os.makedirs(_os.path.dirname(path), exist_ok=True)
		temporary = path + ".tmp"
		# The built-in marker is kept exactly as it was: a save must never make
		# the dictionary look seeded when it never was (the built-in words would
		# never be added), and must never clear it (deleted words would return).
		marker = 0
		offered = None
		try:
			with open(path, "r", encoding="utf-8") as handle:
				saved = json.load(handle)
			marker = int(saved.get("builtin") or 0)
			if isinstance(saved.get("builtin_words"), list):
				offered = saved["builtin_words"]
		except Exception:
			marker = 0
		payload = {"version": 1, "words": entries}
		if marker:
			payload["builtin"] = marker
		if offered is not None:
			# Which built-in words this dictionary has already been offered:
			# losing it would put a word the user deleted back in.
			payload["builtin_words"] = offered
		with open(temporary, "w", encoding="utf-8") as handle:
			json.dump(payload, handle, ensure_ascii=False, indent=1)
		_os.replace(temporary, path)
		_hakaLog("dictionary: saved %d words to %s" % (len(entries), path))
		return True
	except Exception:
		_hakaLog("FAILED: dictionary: could not save %s" % path, _sys.exc_info()[1])
		return False


class WordDialog(wx.Dialog):
	"""One word and how it should be said."""

	def __init__(self, parent, title, word="", spoken=""):
		super().__init__(parent, title=title)
		panel = wx.Panel(self)
		sizer = wx.BoxSizer(wx.VERTICAL)
		wordLabel = wx.StaticText(panel, label="الكلمة:")
		sizer.Add(wordLabel, 0, wx.LEFT | wx.TOP, 8)
		self.wordField = wx.TextCtrl(panel, value=word)
		sizer.Add(self.wordField, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
		spokenLabel = wx.StaticText(panel, label="تتقال إزاي:")
		sizer.Add(spokenLabel, 0, wx.LEFT | wx.TOP, 8)
		self.spokenField = wx.TextCtrl(panel, value=spoken)
		sizer.Add(self.spokenField, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
		hint = wx.StaticText(
			panel,
			label=(
				"اكتب الكلمة زي ما بتتكتب، والبديل زي ما عايز تسمعه. "
				"ينفع حرف لوحده كمان، مثلاً: ذ تتقال ذال."
			),
		)
		sizer.Add(hint, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.okButton = wx.Button(panel, id=wx.ID_OK, label="موافق")
		self.cancelButton = wx.Button(panel, id=wx.ID_CANCEL, label="إلغاء")
		buttons.Add(self.okButton, 0, wx.ALL, 4)
		buttons.Add(self.cancelButton, 0, wx.ALL, 4)
		sizer.Add(buttons, 0, wx.ALIGN_CENTER | wx.BOTTOM, 8)
		panel.SetSizer(sizer)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizerAndFit(outer)
		self.SetSize((480, 240))
		self.Centre()
		self.wordField.SetFocus()


def readDictionaryFile(path):
	"""Entries from a JSON file, or None when the file cannot be understood."""
	data = None
	try:
		with open(path, "rb") as handle:
			raw = handle.read()
	except Exception:
		_hakaLog("FAILED: dictionary: could not read %s" % path, _sys.exc_info()[1])
		return None
	# Windows writes a BOM with Notepad, and an Arabic copy may come from a
	# legacy cp1256 editor: try the encodings that actually occur before giving up.
	for encoding in ("utf-8-sig", "utf-8", "cp1256", "utf-16", "utf-16-le"):
		try:
			data = json.loads(raw.decode(encoding))
			_hakaLog("dictionary: %s read as %s" % (path, encoding))
			break
		except Exception:
			continue
	if data is None:
		_hakaLog("FAILED: dictionary: %s is not JSON in any encoding tried" % path)
		return None
	raw = None
	if isinstance(data, dict):
		raw = data.get("words")
	elif isinstance(data, list):
		raw = data
	if not isinstance(raw, list):
		_hakaLog("dictionary: %s has no word list in it" % path)
		return None
	entries = []
	for item in raw:
		if isinstance(item, dict):
			source = str(item.get("from") or "").strip()
			target = item.get("to")
			if source and isinstance(target, str):
				entries.append({"from": source, "to": target})
		elif isinstance(item, (list, tuple)) and len(item) == 2:
			source = str(item[0] or "").strip()
			if source:
				entries.append({"from": source, "to": str(item[1] or "")})
	return entries


class ConflictDialog(wx.Dialog):
	"""One question: replace the words that are already there, or keep them?"""

	def __init__(self, parent, words):
		super().__init__(parent, title="كلمات موجودة بالفعل")
		panel = wx.Panel(self)
		sizer = wx.BoxSizer(wx.VERTICAL)
		shown = "، ".join(words[:5])
		if len(words) > 5:
			shown += " وغيرهم"
		label = wx.StaticText(
			panel,
			label="%d كلمة موجودة عندك ببديل مختلف: %s" % (len(words), shown),
		)
		sizer.Add(label, 0, wx.ALL, 8)
		question = wx.StaticText(panel, label="تحب أستبدل البديل القديم بالجديد، ولا أسيب القديم؟")
		sizer.Add(question, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.replaceButton = wx.Button(panel, label="استبدل")
		self.keepButton = wx.Button(panel, label="سيب القديم")
		buttons.Add(self.replaceButton, 0, wx.ALL, 4)
		buttons.Add(self.keepButton, 0, wx.ALL, 4)
		sizer.Add(buttons, 0, wx.ALIGN_CENTER | wx.BOTTOM, 8)
		panel.SetSizer(sizer)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizerAndFit(outer)
		self.SetSize((620, 240))
		self.Centre()
		self.replaceButton.Bind(wx.EVT_BUTTON, lambda event: self.EndModal(wx.ID_YES))
		self.keepButton.Bind(wx.EVT_BUTTON, lambda event: self.EndModal(wx.ID_NO))
		self.Bind(wx.EVT_CLOSE, lambda event: self.EndModal(wx.ID_NO))
		self.replaceButton.SetFocus()


#: Where the eSpeak NG fork source (GPL-3.0) is published: the author's own copy
#: in the model repository, 54,125,348 bytes,
#: sha256 d6d1c6444acd0263b2aebcebf87fe516e3a8708fed012af8607ecb8044e9030f
#: (the arz-v2 branch: dictsource/arz_rules, phsource/ph_arz, lang/sem/arz, the C
#: sources and COPYING). It is a third party's link and can move or disappear; if
#: it does, a copy has to be hosted by us and this constant changed.
ESPEAK_SOURCE_URL = (
	"https://huggingface.co/oddadmix/tiny-voca-neural-egyptian-code-switching"
	"/resolve/main/espeak-ng-arz.tar.gz"
)


def _licensesText():
	"""Everything the add-on ships or downloads, with its licence."""
	return "\n".join([
		"التراخيص والمصادر في الحكواتي",
		"",
		"الإضافة نفسها: كود مكتوب لـ الحكواتي بواسطة Mahmoud Nader، وبيشتغل جوه NVDA.",
		"   الرخصة: GPL-3.0-or-later (مش GPL-2.0 فقط، لأن حزمة الصوت فيها فورك eSpeak تحت GPL-3).",
		"من 0.9.32 الإضافة مافيهاش أي بِنَري من طرف تالت. كل اللي تحت ده جوه حزمة الصوت المصري اللي الإضافة بتنزّلها.",
		"",
		"1. موديل tiny-voca-neural-egyptian-code-switching وكوده (arz_frontend وtiny_voca وdizione):",
		"   Apache-2.0 — لـ oddadmix (Ahmed Wasfy)، ومبني على tiny-voca وdizione لـ Muhammed Nazeem.",
		"   المصدر: huggingface.co/oddadmix/tiny-voca-neural-egyptian-code-switching",
		"2. فورك eSpeak NG بصوت القاهرة arz (espeak-ng.exe وlibespeak-ng.dll وبياناته):",
		"   GPL-3.0 أو أحدث — من مشروع eSpeak NG، والفورك لصاحب الموديل.",
		"   المصدر: github.com/espeak-ng/espeak-ng ومصدر الفورك espeak-ng-arz.tar.gz في مستودع الموديل.",
		"   مصدر الفورك عندنا: %s" % ESPEAK_SOURCE_URL,
		"3. ONNX Runtime: MIT — حقوق Microsoft Corporation.",
		"4. NumPy 2.1.3: BSD 3-Clause — حقوق NumPy Developers.",
		"5. OpenBLAS: BSD 3-Clause — حقوق OpenBLAS Project.",
		"6. بيانات النطق الإنجليزي: CMUdict (BSD 2-Clause، حقوق Carnegie Mellon University)",
		"   وبيانات الهموغراف (Apache-2.0).",
		"",
		"نصوص التراخيص كاملة في مجلد LICENSES جوه الإضافة:",
		"Apache-2.0.txt، GPL-3.0.txt، MIT-onnxruntime.txt، onnxruntime-ThirdPartyNotices.txt،",
		"BSD-3-numpy.txt، BSD-3-OpenBLAS.txt، BSD-2-CMUdict.txt، وملف README.txt بالجدول الكامل.",
		"",
		"ملحوظة: piper وlibtashkeel وصوت eSpeak الستوك اتشالوا من الإضافة في 0.9.32.",
	])


class LicensesDialog(wx.Dialog):
	"""التراخيص والمصادر: نص مقروء، من غير أي زر غير الإغلاق."""

	def __init__(self, parent):
		super().__init__(parent, title="تراخيص الحكواتي ومصادره")
		self._build()
		self.Bind(wx.EVT_CLOSE, self.onClose)

	def _build(self):
		panel = wx.Panel(self)
		mainSizer = wx.BoxSizer(wx.VERTICAL)
		mainSizer.Add(wx.StaticText(panel, label="المكوّنات وتراخيصها:"), 0, wx.LEFT | wx.TOP, 8)
		style = getattr(wx, "TE_MULTILINE", 0) | getattr(wx, "TE_READONLY", 0)
		self.text = wx.TextCtrl(panel, value=_licensesText(), style=style)
		mainSizer.Add(self.text, 1, wx.EXPAND | wx.ALL, 8)
		self.closeButton = wx.Button(panel, id=wx.ID_CANCEL, label="إغلاق")
		mainSizer.Add(self.closeButton, 0, wx.ALIGN_CENTER | wx.BOTTOM, 8)
		panel.SetSizer(mainSizer)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizerAndFit(outer)
		try:
			self.SetSize((700, 480))
			self.Centre()
		except Exception:
			pass
		self.closeButton.Bind(wx.EVT_BUTTON, self.onClose)
		wx.CallAfter(self._focusText)

	def _focusText(self):
		try:
			self.text.SetFocus()
		except Exception:
			pass

	def onClose(self, event):
		try:
			self.EndModal(wx.ID_CANCEL)
		except Exception:
			try:
				self.Destroy()
			except Exception:
				pass

	def ShowModal(self):
		wx.CallAfter(self._focusText)
		wx.CallAfter(ui.message, "نافذة التراخيص والمصادر. اقرا النص، وبعدين إغلاق.")
		return super().ShowModal()


class DictionaryDialog(wx.Dialog):
	"""The pronunciation dictionary: list, add, edit, delete."""

	def __init__(self, parent):
		super().__init__(parent, title="قاموس نطق الحكواتي")
		self.entries = loadDictionaryEntries()
		self._build()
		self.Bind(wx.EVT_CLOSE, self.onClose)
		wx.CallAfter(self._focusList)

	def _build(self):
		panel = wx.Panel(self)
		mainSizer = wx.BoxSizer(wx.VERTICAL)
		listLabel = wx.StaticText(panel, label="الكلمات في القاموس:")
		mainSizer.Add(listLabel, 0, wx.LEFT | wx.TOP, 8)
		self.listBox = wx.ListBox(panel, choices=self._choices())
		_setListName(self.listBox, "الكلمات في القاموس")
		if self.entries:
			self.listBox.SetSelection(0)
		mainSizer.Add(self.listBox, 1, wx.EXPAND | wx.ALL, 8)
		self.status = wx.StaticText(panel, label=self._statusText())
		mainSizer.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.addButton = wx.Button(panel, label="أضف كلمة")
		self.editButton = wx.Button(panel, label="عدّل")
		self.deleteButton = wx.Button(panel, label="امسح")
		self.exportButton = wx.Button(panel, label="صدّر القاموس")
		self.importButton = wx.Button(panel, label="استورد قاموس")
		self.closeButton = wx.Button(panel, id=wx.ID_CANCEL, label="إغلاق")
		for button in (
			self.addButton,
			self.editButton,
			self.deleteButton,
			self.exportButton,
			self.importButton,
			self.closeButton,
		):
			buttons.Add(button, 0, wx.ALL, 4)
		mainSizer.Add(buttons, 0, wx.ALIGN_CENTER | wx.BOTTOM, 8)
		panel.SetSizer(mainSizer)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizerAndFit(outer)
		self.SetSize((620, 420))
		self.Centre()
		self.addButton.Bind(wx.EVT_BUTTON, self.onAdd)
		self.editButton.Bind(wx.EVT_BUTTON, self.onEdit)
		self.deleteButton.Bind(wx.EVT_BUTTON, self.onDelete)
		self.exportButton.Bind(wx.EVT_BUTTON, self.onExport)
		self.importButton.Bind(wx.EVT_BUTTON, self.onImport)
		self.closeButton.Bind(wx.EVT_BUTTON, self.onClose)
		self.listBox.Bind(wx.EVT_LISTBOX, self.onSelectionChanged)
		self._updateButtons()

	def _choices(self):
		if not self.entries:
			return ["القاموس فاضي. اضغط أضف كلمة."]
		return ["%s ← تتقال: %s" % (entry["from"], entry["to"]) for entry in self.entries]

	def _statusText(self):
		if not self.entries:
			return "مفيش كلمات. الحكواتي بيقرا كل حاجة زي ما هي. ينفع تضيف حرف لوحده أو كلمة."
		return "%d مدخل (كلمة أو حرف). التعديل بيتطبق على القراية الجاية على طول." % len(self.entries)

	def _focusList(self):
		try:
			self.listBox.SetFocus()
		except Exception:
			pass

	def _updateButtons(self):
		hasSelection = bool(self.entries) and self.listBox.GetSelection() != wx.NOT_FOUND
		self.editButton.Enable(hasSelection)
		self.deleteButton.Enable(hasSelection)

	def onSelectionChanged(self, event):
		self._updateButtons()
		index = self.listBox.GetSelection()
		if 0 <= index < len(self.entries):
			entry = self.entries[index]
			ui.message("الكلمة %s تتقال %s" % (entry["from"], entry["to"]))

	def _refresh(self, selectIndex=None):
		self.listBox.Set(self._choices())
		if self.entries:
			index = selectIndex if selectIndex is not None else 0
			index = max(0, min(index, len(self.entries) - 1))
			self.listBox.SetSelection(index)
		self.status.SetLabel(self._statusText())
		self._updateButtons()

	def onAdd(self, event):
		dialog = WordDialog(self, "أضف كلمة للقاموس")
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			word = dialog.wordField.GetValue().strip()
			spoken = dialog.spokenField.GetValue().strip()
		finally:
			dialog.Destroy()
		if not word:
			ui.message("مافيش كلمة. ماضفتش حاجة.")
			return
		self.entries.append({"from": word, "to": spoken})
		saved = saveDictionaryEntries(self.entries)
		self._refresh(len(self.entries) - 1)
		if saved:
			ui.message("اتضافت %s، هتتقال %s" % (word, spoken or word))
		else:
			ui.message("اتضافت %s بس ماقدرتش أحفظ القاموس على القرص." % word)

	def onEdit(self, event):
		index = self.listBox.GetSelection()
		if not (0 <= index < len(self.entries)):
			ui.message("اختار كلمة الأول.")
			return
		entry = self.entries[index]
		dialog = WordDialog(self, "عدّل الكلمة", entry["from"], entry["to"])
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			word = dialog.wordField.GetValue().strip()
			spoken = dialog.spokenField.GetValue().strip()
		finally:
			dialog.Destroy()
		if not word:
			ui.message("مافيش كلمة. ماغيرتش حاجة.")
			return
		self.entries[index] = {"from": word, "to": spoken}
		saved = saveDictionaryEntries(self.entries)
		self._refresh(index)
		if saved:
			ui.message("اتعدلت: %s هتتقال %s" % (word, spoken or word))
		else:
			ui.message("اتعدلت بس ماقدرتش أحفظ القاموس على القرص.")

	def onDelete(self, event):
		index = self.listBox.GetSelection()
		if not (0 <= index < len(self.entries)):
			ui.message("اختار كلمة الأول.")
			return
		entry = self.entries.pop(index)
		saved = saveDictionaryEntries(self.entries)
		self._refresh(min(index, len(self.entries) - 1) if self.entries else None)
		if saved:
			ui.message("اتمسحت %s" % entry["from"])
		else:
			ui.message("اتمسحت %s بس ماقدرتش أحفظ القاموس على القرص." % entry["from"])

	def onExport(self, event):
		"""Write the dictionary to a file the user picks."""
		dialog = wx.FileDialog(
			self,
			"صدّر القاموس",
			defaultFile="dictionary.json",
			wildcard="JSON (*.json)|*.json",
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			target = dialog.GetPath()
		finally:
			dialog.Destroy()
		if not target:
			return
		try:
			with open(target, "w", encoding="utf-8") as handle:
				json.dump({"version": 1, "words": self.entries}, handle, ensure_ascii=False, indent=1)
		except Exception:
			_hakaLog("FAILED: dictionary: could not export to %s" % target, _sys.exc_info()[1])
			ui.message("مش قادر أكتب الملف. جرب مكان تاني.")
			return
		_hakaLog("dictionary: exported %d words to %s" % (len(self.entries), target))
		ui.message("اتصدّر القاموس: %d مدخل في %s" % (len(self.entries), target))

	def onImport(self, event):
		"""Add the entries of a file the user picks, asking about conflicts."""
		dialog = wx.FileDialog(
			self,
			"استورد قاموس",
			wildcard="JSON (*.json)|*.json",
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			source = dialog.GetPath()
		finally:
			dialog.Destroy()
		if not source:
			return
		incoming = readDictionaryFile(source)
		if incoming is None:
			ui.message("الملف ده مش قاموس مفهوم. لازم يكون ملف JSON فيه كلمات وبدايلها.")
			return
		known = {entry["from"]: entry["to"] for entry in self.entries}
		conflicts = [
			entry["from"] for entry in incoming
			if entry["from"] in known and known[entry["from"]] != entry["to"]
		]
		replace = False
		if conflicts:
			question = ConflictDialog(self, conflicts)
			try:
				answer = question.ShowModal()
			finally:
				question.Destroy()
			replace = answer == wx.ID_YES
		added = 0
		skipped = 0
		replaced = 0
		for entry in incoming:
			word = entry["from"]
			current = known.get(word)
			if current is None:
				self.entries.append({"from": word, "to": entry["to"]})
				known[word] = entry["to"]
				added += 1
			elif current == entry["to"]:
				skipped += 1
			elif replace:
				for existing in self.entries:
					if existing["from"] == word:
						existing["to"] = entry["to"]
						break
				known[word] = entry["to"]
				replaced += 1
			else:
				skipped += 1
		saved = saveDictionaryEntries(self.entries)
		self._refresh(0 if self.entries else None)
		summary = "اتضاف %d، واتخطى %d" % (added, skipped)
		if replaced:
			summary += "، واتبدل %d" % replaced
		if saved:
			ui.message("خلص الاستيراد: " + summary)
		else:
			ui.message("خلص الاستيراد: " + summary + "، بس ماقدرتش أحفظ القاموس على القرص.")

	def onClose(self, event):
		try:
			self.EndModal(wx.ID_CANCEL)
		except Exception:
			try:
				self.Destroy()
			except Exception:
				pass


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	#: The add-on binds no keyboard shortcuts at all, by the user's request.
	#: Everything is reached from the NVDA menu: NVDA+N, Preferences, الحكواتي.

	def __init__(self):
		_hakaLog("start: building the الحكواتي global plugin, version %s, python %s" % (
			_hakaVersion(), _sys.version.split()[0],
		))
		_hakaLog("start: the debug log is at %s" % (LOG_STATE.get("path") or "NOWHERE, logging failed"))
		try:
			super().__init__()
		except Exception as initError:
			_hakaLog("FAILED: globalPluginHandler.GlobalPlugin.__init__ raised", initError)
		self._subMenu = None
		self._menuItem = None
		try:
			seedBuiltinWords()
		except Exception:
			_hakaLog("FAILED: could not add the built-in words", _sys.exc_info()[1])
		self._menuActions = {}
		try:
			self._buildMenu()
			_hakaLog("ok: the NVDA menu was built with %d items and no keyboard shortcuts" % (
				len(self._menuActions),
			))
		except Exception as menuError:
			_hakaLog("FAILED: could not build the NVDA menu, so the submenu will be missing", menuError)
			log.error("الحكواتي: could not build the NVDA menu", exc_info=True)
		_registerEmojiFilter()

	def terminate(self):
		try:
			if self._menuItem is not None:
				parentMenu = getattr(self, "_parentMenu", None)
				if parentMenu is not None:
					parentMenu.Remove(self._menuItem)
		except Exception:
			pass
		try:
			if self._subMenu is not None:
				self._subMenu.Destroy()
		except Exception:
			pass
		self._subMenu = None
		self._menuItem = None
		_unregisterEmojiFilter()
		# Take the pack folders back out of sys.path: leaving them behind would
		# let them shadow NVDA's own modules for the rest of the session.
		for path in list(_EGY_PATH_ENTRIES):
			try:
				if path in sys.path:
					sys.path.remove(path)
			except Exception:
				pass
		del _EGY_PATH_ENTRIES[:]
		super().terminate()

	# ----- NVDA menu: NVDA+N, Preferences, الحكواتي -----

	def _buildMenu(self):
		self._subMenu = wx.Menu()
		trayIcon = gui.mainFrame.sysTrayIcon
		# NVDA binds every menu item like this: on the tray icon, for that one
		# item. Binding a catch-all EVT_MENU on the main frame does NOT receive
		# events from the tray icon's popup menu (that is what broke 0.7.0-0.7.2).
		bound = 0
		for key, label in (
			("manager", "إدارة الأصوات..."),
			("dictionary", "قاموس النطق..."),
			("status", "حالة المحرك"),
			("test", "اختبار الصوت"),
			("licenses", "التراخيص والمصادر..."),

		):
			item = self._subMenu.Append(wx.ID_ANY, label)
			self._menuActions[item.GetId()] = key
			try:
				trayIcon.Bind(wx.EVT_MENU, self._onMenuCommand, item)
				bound += 1
			except Exception as bindError:
				_hakaLog("FAILED: could not bind menu item %s on the tray icon" % key, bindError)
		preferencesMenu = getattr(trayIcon, "preferencesMenu", None)
		if preferencesMenu is None:
			_hakaLog("warning: sysTrayIcon.preferencesMenu is missing, falling back to the main NVDA menu")
		self._parentMenu = preferencesMenu or trayIcon.menu
		self._menuItem = self._parentMenu.AppendSubMenu(self._subMenu, "الحكواتي")
		# Extra safety net: some wx builds deliver menu events to the frame or
		# to the menu itself instead of the tray icon.
		for target, name in ((gui.mainFrame, "main frame"), (self._subMenu, "submenu")):
			try:
				target.Bind(wx.EVT_MENU, self._onMenuCommand)
			except Exception as bindError:
				_hakaLog("warning: could not bind EVT_MENU on the %s" % name, bindError)
		_hakaLog("ok: submenu added under %s, %d/%d items bound on the tray icon, ids %s" % (
			"Preferences" if preferencesMenu is not None else "the main menu",
			bound,
			len(self._menuActions),
			", ".join(str(i) for i in self._menuActions),
		))

	def _onMenuCommand(self, event):
		action = self._menuActions.get(event.GetId())
		_hakaLog("menu: id %s -> %s" % (event.GetId(), action))
		if action is None:
			event.Skip()
			return
		try:
			self._runMenuAction(action)
		except Exception as actionError:
			_hakaLog("FAILED: menu action %s raised" % action, actionError)
			ui.message("حصل خطأ في تنفيذ الأمر. التفاصيل في ملف haka-debug.log")

	def _runMenuAction(self, action):
		_hakaLog("action: %s" % action)
		if action == "manager":
			self._openDialog()
		elif action == "dictionary":
			self._openDictionary()
		elif action == "status":
			self._reportStatus()
		elif action == "test":
			self._testVoice()
		elif action == "licenses":
			self._licenses()

		else:
			_hakaLog("action: unknown action %r, nothing to do" % (action,))
			ui.message("الأمر ده مش معروف في النسخة الحالية من الحكواتي.")

	# ----- actions -----

	def _openDictionary(self):
		_hakaLog("dialog: opening the pronunciation dictionary")
		if getattr(self, "_dictionaryOpen", False):
			_hakaLog("dialog: the dictionary is already open, ignoring the second request")
			return
		self._dictionaryOpen = True
		try:
			dialog = DictionaryDialog(gui.mainFrame)
			dialog.ShowModal()
			dialog.Destroy()
			_hakaLog("dialog: the dictionary was closed")
		except Exception:
			_hakaLog("FAILED: dialog: the dictionary could not open", _sys.exc_info()[1])
			ui.message("مش قادر أفتح القاموس. التفاصيل في ملف haka-debug.log")
		finally:
			self._dictionaryOpen = False

	def _licenses(self):
		_hakaLog("dialog: opening the licences and sources")
		if getattr(self, "_licensesOpen", False):
			_hakaLog("dialog: the licences window is already open, ignoring the second request")
			return
		self._licensesOpen = True
		try:
			dialog = LicensesDialog(gui.mainFrame)
			dialog.ShowModal()
			dialog.Destroy()
			_hakaLog("dialog: the licences window was closed")
		except Exception:
			_hakaLog("FAILED: the licences window could not open", _sys.exc_info()[1])
			ui.message("مش قادر أفتح نافذة التراخيص. التفاصيل في ملف haka-debug.log")
		finally:
			self._licensesOpen = False

	def _openDialog(self):
		_hakaLog("dialog: opening the voice manager")
		if getattr(self, "_dialogOpen", False):
			_hakaLog("dialog: already open, ignoring the second request")
			return
		self._dialogOpen = True
		try:
			self._openDialogInner()
		finally:
			self._dialogOpen = False

	def _openDialogInner(self):
		if piperArabic is None:
			_hakaLog("dialog: the driver module is not loaded, cannot open")
			ui.message("وحدة الحكواتي مش محملة. راجع سجل NVDA.")
			return
		try:
			dialog = VoicesDialog(gui.mainFrame)
			_hakaLog("dialog: built with %d catalog voices" % len(dialog.entries))
		except Exception as dialogError:
			_hakaLog("FAILED: could not build the voices dialog", dialogError)
			log.error("الحكواتي: could not build the voices dialog", exc_info=True)
			ui.message("نافذة إدارة الأصوات مش عايزة تفتح. جرب تقفل NVDA وتفتحه تاني.")
			return
		try:
			dialog.ShowModal()
		finally:
			try:
				dialog.Destroy()
			except Exception:
				pass

	def _reportStatus(self):
		_hakaLog("status: reporting")
		if piperArabic is None:
			ui.message("وحدة الحكواتي مش محملة. راجع سجل NVDA.")
			return
		try:
			self._reportStatusInner()
		except Exception:
			_hakaLog("FAILED: the status report raised", _sys.exc_info()[1])
			ui.message("مش قادر أقرا حالة المحرك. التفاصيل في haka-debug.log")

	def _reportStatusInner(self):
		ok, reason, detail = piperArabic.readiness()
		_hakaLog("status: readiness=%s (%s)" % (reason, detail))
		if reason == "engine-missing":
			parts = ["ملفات المحرك ناقصة، والإضافة محتاجة تثبيت تاني."]
		elif reason == "no-voice":
			parts = ["الصوت المصري مش متثبت. افتح إدارة الأصوات ونزّل الشحنة المصرية."]
		elif not ok:
			parts = ["المحرك موجود بس مش بينطق. التفاصيل في haka-debug.log."]
		else:
			names = "، ".join(voice["name"] for voice in piperArabic.installedVoices())
			parts = ["المحرك شغال، والأصوات المتثبتة: %s." % names]
		if ok and _egyReady():
			parts.append("والصوت المصري متثبت.")
		if LOG_STATE.get("path") is None:
			parts.append("بس مش قادر أكتب ملف السجل.")
		elif LOG_STATE.get("failed"):
			parts.append("وفي %d محاولة كتابة للسجل فشلت." % LOG_STATE["failed"])
		ui.message(" ".join(parts))

	def _testVoice(self):
		_hakaLog("test: starting")
		if piperArabic is None:
			ui.message("وحدة الحكواتي مش محملة.")
			return
		if not piperArabic.installedVoices():
			ui.message("مفيش صوت متثبت. افتح إدارة الأصوات ونزّل صوت الأول.")
			return
		voiceId = (piperArabic.allVoices() or [{"id": "egyptian"}])[0]["id"]
		try:
			from synthDriverHandler import getSynth

			synth = getSynth()
			if getattr(synth, "name", "") == "piperArabic":
				voiceId = synth.voice
		except Exception:
			pass
		ui.message("بختبر الحكواتي...")
		threading.Thread(target=self._speakTest, args=(voiceId,), daemon=True).start()



	def _speakTest(self, voiceId):
		try:
			piperArabic.speakToPlayer(TEST_SENTENCE, voiceId=voiceId)
		except Exception:
			log.error("الحكواتي: test voice failed", exc_info=True)

	# ----- no shortcuts -----
	#
	# This add-on deliberately binds no keys. The three menu items above are the
	# only way in, so nothing can clash with NVDA's own shortcuts or with the
	# user's other add-ons.


_hakaLog("ready: globalPlugins/hakawatiVoices.py finished loading, GlobalPlugin defined")
