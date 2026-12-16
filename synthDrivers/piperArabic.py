# -*- coding: utf-8 -*-
# NVDA synthesizer driver: الحكواتي, an offline Arabic neural voice.
#
# Engine: the Egyptian neural voice (tiny-voca-neural, Apache-2.0), running
# fully offline from the Egyptian pack the voice manager downloads
# inside this add-on.
#
# Design notes:
#  * The model is loaded once and kept alive, so a phrase costs one forward
#    pass instead of a model load.
#  * Every synthesized phrase is cached in memory, so repeated UI labels
#    (the bulk of screen reader speech) play with no synthesis cost at all.
#  * Synthesis and audio feeding happen on a worker thread; speak() only
#    queues work so NVDA never blocks.

import json
import os
import queue
import re
import threading
import time
from collections import OrderedDict

import os as _os
import sys as _sys
import time as _time
import traceback as _traceback


_VERSION_CACHE = {"value": None}


def _hakaVersion():
	"""Add-on version, read once from manifest.ini and then remembered."""
	if _VERSION_CACHE["value"] is not None:
		return _VERSION_CACHE["value"]
	value = _hakaVersionFromDisk()
	_VERSION_CACHE["value"] = value
	return value


def _hakaVersionFromDisk():
	"""The version as written in manifest.ini."""
	try:
		path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "manifest.ini")
		with open(path, "r", encoding="utf-8") as manifestFile:
			for line in manifestFile:
				if line.strip().startswith("version"):
					return line.split("=", 1)[1].strip()
	except Exception:
		pass
	return "?"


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


#: One open log file, kept open so a busy screen reader does not open and close
#: it for every line. Rotated at 5 MB so it can never grow without end.
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_STATE = {"path": None, "handle": None, "size": 0}


def _rotateLog():
	"""Close the log and move it aside to haka-debug.log.1. Never raises."""
	state = _LOG_STATE
	handle = state.get("handle")
	state["handle"] = None
	try:
		if handle is not None:
			handle.close()
	except Exception:
		pass
	path = state.get("path")
	if not path:
		return
	try:
		backup = path + ".1"
		if _os.path.isfile(backup):
			_os.remove(backup)
		_os.rename(path, backup)
	except Exception:
		pass
	state["size"] = 0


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
		state = _LOG_STATE
		if state.get("handle") is not None:
			try:
				state["handle"].write(line + "\n")
				state["handle"].flush()
				state["size"] = state.get("size", 0) + len(line) + 1
				if state["size"] > _LOG_MAX_BYTES:
					_rotateLog()
				return True
			except Exception:
				state["handle"] = None
		for path in _logTargets():
			try:
				folder = _os.path.dirname(path)
				if not _os.path.isdir(folder):
					_os.makedirs(folder, exist_ok=True)
				handle = open(path, "a", encoding="utf-8")
				try:
					size = _os.path.getsize(path)
				except Exception:
					size = 0
				state["path"] = path
				state["handle"] = handle
				state["size"] = size
				handle.write(line + "\n")
				handle.flush()
				return True
			except Exception:
				continue
	except Exception:
		pass
	return False





try:
	import config
	import nvwave
	from autoSettingsUtils.driverSetting import BooleanDriverSetting, DriverSetting, NumericDriverSetting
	from logHandler import log
	from speech.commands import BreakCommand, IndexCommand

	try:
		from speech.commands import LangChangeCommand
	except Exception:
		LangChangeCommand = None
	from synthDriverHandler import SynthDriver as _BaseSynthDriver
	from synthDriverHandler import VoiceInfo, synthDoneSpeaking, synthIndexReached
except Exception as importError:
	_hakaLog("FAILED: synthDrivers/piperArabic.py could not import the NVDA modules", importError)
	raise

try:
	import versionInfo as _versionInfo
	_nvdaVersion = _versionInfo.version
except Exception:
	_nvdaVersion = "?"
_hakaLog("loaded: synthDrivers/piperArabic.py (NVDA %s, python %s)" % (_nvdaVersion, _sys.version.split()[0]))

ADDON_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
#: Engine that ships inside the add-on (the full build has one; the light
#: build has none and downloads it on first run).
#: The Arabic voices bundled in this add-on. Everything here runs offline.
#: The voices the add-on offers by itself. The Arabic piper voices were removed
#: on the user's request: they made the engine hang. The Egyptian pack is the
#: default voice, and English comes from the catalog when it is downloaded.
VOICES = (
	{
		"id": "egyptian",
		"name": "مصري — راجل",
		"model": "",
		"language": "ar-EG",
		"kind": "egyptian",
		"voiceIndex": 0,
	},
	{
		"id": "egyptian-female",
		"name": "مصري — ست",
		"model": "",
		"language": "ar-EG",
		"kind": "egyptian",
		"voiceIndex": 1,
	},
)

SAMPLE_RATE = 22050
BYTES_PER_SEC = SAMPLE_RATE * 2
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

#: Sentences longer than this are split before synthesis so the first audio
#: starts sooner and cancel stays responsive.
#: Mahmoud's report: the voice is slow in chat apps (Unigram, browsers), where
#: every message is a short line. A long piece is synthesized in one go, so the
#: user waits for the whole line before hearing a word. 90 characters is about
#: one short sentence, which keeps the wait to the first word short and still
#: leaves the model enough words to place the stress correctly.
MAX_CHUNK = 90

#: How long the driver stays silent before it asks NVDA for another voice:
#: several phrases in a row, and at least this many seconds, so a slow start
#: is never counted as a failure.
SILENT_PHRASES_BEFORE_GIVING_UP = 4
SILENT_SECONDS_BEFORE_GIVING_UP = 15.0

_PUNCTUATION_BREAKS = ".\n!?؟،;؛"

#: Shown as "اللهجات" in the voice settings dialog and as "لهجة" in the
#: speech settings ring.
#: The long emphatic vowel the user picked by ear (ط ض ص ظ). A checkbox, so the
#: voice settings dialog builds it as a checkbox and not as a broken list.
EMPHATIC_SETTING = BooleanDriverSetting(
	"emphaticLong",
	"تفخيم مطوّل (ɑː)",
	defaultVal=True,
	displayName="تفخيم مطوّل",
)

#: A word that starts with a bare alef (ا) - the article, or a wasl verb such as
#: استنى/اتكلم/اتنين - has no glottal stop in Egyptian: "estanna", not
#: "ʔistanna". A checkbox like the one above, on by default because the stop is
#: a sound the user does not say; the words written with a hamza keep theirs.
#: A ق written in the word is said as a real qaf. Mahmoud's report on
#: 2026-12-16: «إيقاف مؤقت» came out «إيئاف مؤئت». On by default; the user can
#: turn it off in the voice settings if he prefers the old sound.
QAF_SETTING = BooleanDriverSetting(
	"keepQaf",
	"القاف قاف",
	defaultVal=True,
	displayName="القاف قاف",
)

WASL_SETTING = BooleanDriverSetting(
	"waslHamza",
	"همزة الوصل مصري",
	defaultVal=True,
	displayName="همزة الوصل مصري",
)

#: How long a pause after punctuation may be, as a percentage of the map in
#: the engine. 100 % is the measured map; 0 removes the long pauses entirely.
PAUSE_SETTING = NumericDriverSetting(
	"pauseScale",
	"طول السكوت (%)",
	defaultVal=100,
	minVal=0,
	maxVal=150,
	displayName="طول السكوت",
)

DIALECT_SETTING = DriverSetting(
	"voice",
	"اللهجات",
	availableInSettingsRing=True,
	displayName="لهجة",
)

class _SettingChoice(object):
	"""One option in a list of choices, the shape NVDA's dialog expects."""

	def __init__(self, id, displayName):
		self.id = id
		self.displayName = displayName


def _dataDir():
	"""Per user folder for everything downloaded (survives add-on updates)."""
	base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or os.path.expanduser("~")
	return os.path.join(base, "piperArabicVoice")


















#: Voice files this add-on no longer offers. They are removed on start so a
#: broken download of one of them can never hang the engine again.
RETIRED_VOICES = (
	"ar_JO-kareem-low.onnx",
	"ar_JO-kareem-low.onnx.json",
	"emirati-female.onnx",
	"emirati-female.onnx.json",
	"en_US-lessac-medium.onnx",
	"en_US-lessac-medium.onnx.json",
)




def _egyModule():
	"""The add-on module that owns the Egyptian pack. Imported lazily."""
	try:
		from globalPlugins import hakawatiVoices

		return hakawatiVoices
	except Exception:
		_hakaLog("FAILED: the module that owns the Egyptian engine could not be imported", _sys.exc_info()[1])
		return None


#: Everything the Egyptian pack must contain before it can speak.
EGYPTIAN_PACK_FILES = (
	"model.onnx",
	"code",
	"phonemizer",
	"espeak",
	os.path.join("pylibs", "numpy"),
	os.path.join("pylibs", "onnxruntime"),
)


def egyptianDir():
	"""Where the Egyptian pack is unpacked."""
	base = os.environ.get("APPDATA") or os.path.expanduser("~")
	return os.path.join(base, "nvda", "alhakawati", "egyptian")


def egyptianReady():
	"""True when the Egyptian pack is unpacked and usable.

	Checked straight from the disk, with no import of any other add-on module:
	NVDA calls this while building the voice list, so it has to be cheap and it
	must never drag the global plugin into the middle of speech start up.
	"""
	try:
		root = egyptianDir()
		for name in EGYPTIAN_PACK_FILES:
			if not os.path.exists(os.path.join(root, name)):
				return False
		return True
	except Exception:
		_hakaLog("FAILED: egyptianReady raised", _sys.exc_info()[1])
		return False


def getEgyptianEngine(voiceIndex=0):
	"""The Egyptian engine for one speaker, owned by the global plugin module."""
	module = _egyModule()
	if module is None:
		raise RuntimeError("the Egyptian engine module is not loaded")
	return module.getEgyptianEngine(voiceIndex)




_catalogCache = {"mtime": None, "entries": []}






def loadCatalog():
	"""Piper voices are gone: the voice manager lists the Egyptian voices only."""
	return []


def allVoices():
	"""Every voice this add-on offers: the two Egyptian speakers."""
	return [dict(voice) for voice in VOICES]


def isInstalled(entry):
	"""The Egyptian pack is the only voice: it is installed or it is not."""
	if not entry:
		return False
	return entry.get("kind") == "egyptian" and egyptianReady()


def _userVoicesDir():
	"""Kept for the voice manager, which has no piper voices to download now."""
	return _dataDir()


def deleteVoice(entry):
	"""No downloaded voices are left to delete; the pack is removed its own way."""
	_hakaLog("voices: delete asked for %r, but only the Egyptian pack is used" % (entry,))
	return False


def speakToPlayer(text, voiceId=None, lengthScale=1.0):
	"""Say a short sample with the Egyptian voice (the manager's preview button)."""
	info = voiceInfo(voiceId or "")
	engine = getEgyptianEngine(info.get("voiceIndex", 0))
	engine.load()
	engine.speakSample(text)


def readiness():
	"""(ok, reason, detail): why the voice can or cannot speak right now."""
	root = egyptianDir()
	try:
		if not os.path.isdir(root):
			# Nothing there at all: the pack was never downloaded.
			return (False, "no-voice", "the Egyptian pack is not installed in %s" % (root,))
		missing = [name for name in EGYPTIAN_PACK_FILES if not os.path.exists(os.path.join(root, name))]
	except Exception:
		missing = ["everything"]
	if missing:
		# The folder exists but files are missing: a broken or half unpacked
		# pack, which needs a fresh download rather than a first one.
		return (
			False,
			"engine-missing",
			"the Egyptian pack in %s is incomplete (missing: %s)" % (root, ", ".join(missing)),
		)
	return (True, "ok", "Egyptian pack in %s" % (root,))


def voiceInfo(voiceId):
	for voice in allVoices():
		if voice["id"] == voiceId:
			return voice
	return allVoices()[0]




def installedVoices():
	"""Voices that can really speak on this machine: the Egyptian pack."""
	if not egyptianReady():
		return []
	return allVoices()


def availableVoices():
	"""Voices NVDA may offer. Installed ones only.

	When nothing is installed we still return one entry so NVDA keeps a
	working voice list, but its name says clearly that nothing is installed.
	"""
	voices = installedVoices()
	if voices:
		return voices
	fallback = dict(allVoices()[0])
	fallback["name"] = "مفيش صوت متثبت — افتح إدارة الأصوات ونزّل صوت"
	return [fallback]


























#: Emoji, pictographs and the joiners that glue them together.
_EMOJI_RE = re.compile(
	"["
	"\U0001F000-\U0001FAFF"  # faces, hands, animals, food, flags, skin tones
	"\u2300-\u23FF"  # hourglass, watch, alarm clock
	"\u2600-\u27BF"  # sun, hearts, check marks, dingbats
	"\u2B00-\u2BFF"  # extra arrows and stars
	"\u3030\u303D\u3297\u3299"
	"\u2049\u203C\u2122\u2139"
	"\uFE00-\uFE0F"  # variation selectors
	"\u200D"  # zero width joiner
	"\u20E3"  # keycap combiner
	"]+"
)


def _stripEmoji(text, quiet=False):
	"""Remove emoji, so the voice never reads their names out loud.

	The phonemizer used by the piper voices turns one crying face into
	"وجه يبكي بكاءً مرتفعاً", which cuts a sentence in half. The user asked for
	the names to stop, so they are dropped before anything is phonemized.
	"""
	if not text:
		return text
	cleaned = _EMOJI_RE.sub(" ", text)
	if cleaned == text:
		return text
	cleaned = " ".join(cleaned.split())
	if not quiet:
		_hakaLog("text: dropped emoji, %d characters left to read" % len(cleaned))
	return cleaned


#: Arabic-Indic and Persian digits, mapped to the digits the voice can read.
#: The voice returns no audio at all for ٠-٩, so a number would vanish.
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

#: Symbols the voice cannot say. They are replaced by the words a person says.
_SYMBOL_WORDS = (
	("%", " في المية "),
	("٪", " في المية "),
	("@", " آت "),
	("&", " و "),
	("#", " نمبر "),
	("°", " درجة "),
	("×", " في "),
	("÷", " على "),
	("+", " زائد "),
	("=", " يساوي "),
	("©", " حقوق "),
	("™", " علامة تجارية "),
)


#: How a decimal point is said. The user heard the three ways and chose "nota":
#: 0.9.45 -> "صفر نقطة تسعة نقطة خمسة وأربعين", 1.0 -> "واحد نقطة صفر".
#: "digits" leaves a version chain to the front end ("صفر تسعة خمسة وأربعين"),
#: "fasla" says فاصِلة instead of نقطة. This is the one line to change.
VERSION_STYLE = "nota"

#: "فاصِلة" with the kasra is what the front end itself says for a decimal point
#: (fɑːselɑ); without it the word comes out "fasla".
_VERSION_SEPARATOR = {"digits": "", "fasla": " فاصِلة ", "nota": " نقطة "}

#: A number with a decimal point, or a version string with several.
#: The lookaheads allow a sentence full stop right after a version ("0.9.45.")
#: and refuse another decimal digit, so a date or a longer number is not cut.
_DECIMAL_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)+)(?!\d)(?!\.\d)")

#: The fractions the front end already says as a word of its own: 2.5 is
#: "اتنين ونص", 1.25 "واحد وربع", 1.75 "واحد وتلات تربع", 0.5 "نص". Those are
#: left exactly as the front end says them, and only the others are rewritten.
_FRACTION_WORDS = {"5": "ونص", "25": "وربع", "75": "وتلات تربع"}
_FRACTION_WORDS_ALONE = {"5": "نص", "25": "ربع", "75": "تلات تربع"}


def _sayDecimal(match):
	"""Say a decimal so that no part of it is lost.

	The front end drops a fraction of zeros completely: "1.0" is said "واحد".
	A version string ("0.9.45") is already said in full, so it is left alone
	unless the user chose a separator style.
	"""
	raw = match.group(1)
	parts = raw.split(".")
	fraction = parts[-1]
	separator = _VERSION_SEPARATOR.get(VERSION_STYLE, "")
	before = match.string[match.start() - 1:match.start()] if match.start() else ""
	if before and before.isascii() and before.isalpha():
		# "v1.0": a Latin letter in front makes the front end read the number in
		# English, or say nothing at all, so the whole number is written in Arabic.
		whole = parts[0]
		try:
			wholeWord = _arabicNumber(int(whole))
		except (TypeError, ValueError):
			wholeWord = whole
		if len(parts) == 2 and fraction in _FRACTION_WORDS:
			if whole.strip("0") == "":
				return " %s " % _FRACTION_WORDS_ALONE[fraction]
			return " %s %s " % (wholeWord, _FRACTION_WORDS[fraction])
		words = []
		for part in parts:
			try:
				words.append(_arabicNumber(int(part)))
			except (TypeError, ValueError):
				words.append(part)
		return " " + (separator or " فاصِلة ").join(words) + " "
	if len(parts) > 2:
		# a version string: 0.9.45
		return separator.join(parts) if separator else raw
	if fraction in _FRACTION_WORDS:
		# 2.5 / 1.25 / 1.75 / 0.5 / 0.25: the front end already says these right.
		return raw
	if fraction and len(fraction) <= 2:
		# 1.0 would be said "واحد" and 3.14 "تلاتة فاصلة أربعتاشر": the user's word
		# for the point is used instead, and a zero fraction is never dropped.
		if separator:
			return separator.join(parts)
		if set(fraction) == {"0"}:
			return parts[0] + " فاصِلة " + "صفر"
	return raw


#: A duration or a clock time, like 0:39 or 12:39.
_TIME_RE = re.compile(
	r"(?<![\d:])(\d{1,2}):(\d{2})(?:\s*([صم])(?![ء-ي])|\s*([AaPp]\.?[Mm]\.?))?(?![\d:])"
)


def _arabicCount(number, one, two, few, many):
	"""Pick the Arabic word that fits a count."""
	if number == 1:
		return one
	if number == 2:
		return two
	if 3 <= number <= 10:
		return "%d %s" % (number, few)
	return "%d %s" % (number, many)


#: The numbers the way an Egyptian says them, 0 to 19.
_NUMBER_WORDS = (
	"صفر", "واحد", "اتنين", "تلاتة", "أربعة", "خمسة", "ستة", "سبعة", "تمانية", "تسعة",
	"عشرة", "حداشر", "اتناشر", "تلاتاشر", "أربعتاشر", "خمستاشر", "ستاشر", "سبعتاشر",
	"تمنتاشر", "تسعتاشر",
)

#: The tens, 20 to 50.
_TENS_WORDS = {
	2: "عشرين",
	3: "تلاتين",
	4: "أربعين",
	5: "خمسين",
	6: "ستين",
	7: "سبعين",
	8: "تمانين",
	9: "تسعين",
}


def _arabicNumber(number):
	"""A number as words, so nothing has to be read as digits."""
	try:
		number = int(number)
	except (TypeError, ValueError):
		return str(number)
	if 0 <= number < 20:
		return _NUMBER_WORDS[number]
	tens, unit = divmod(number, 10)
	word = _TENS_WORDS.get(tens)
	if word is None:
		return str(number)
	if unit:
		return "%s و%s" % (_NUMBER_WORDS[unit], word)
	return word


def _countWord(number, one, two, few, many):
	"""The number as words with the unit that fits it."""
	if number == 1:
		return one
	if number == 2:
		return two
	word = _arabicNumber(number)
	if 3 <= number <= 10:
		return "%s %s" % (word, few)
	return "%s %s" % (word, many)


def _secondsWord(number):
	"""Seconds in the words an Egyptian actually says."""
	return _countWord(number, "تانية واحدة", "تانتين", "ثواني", "تانية")


#: The short counting form the user asked for: "تلات دقايق", not "تلاتة دقايق".
_COUNTING_WORDS = {
	3: "تلات",
	4: "أربع",
	5: "خمس",
	6: "ست",
	7: "سبع",
	8: "تمان",
	9: "تسع",
	10: "عشر",
}


def _minutesWord(number):
	"""Minutes as the user wants them: 1 = دقيقة, 2 = دقيقتين, 3-10 short form."""
	if number == 1:
		return "دقيقة"
	if number == 2:
		return "دقيقتين"
	if number in _COUNTING_WORDS:
		return "%s دقايق" % _COUNTING_WORDS[number]
	return "%s دقيقة" % _arabicNumber(number)


def _sayTime(match):
	"""Say a time in words, with no digits and no punctuation in the result.

	"6:45" -> "ستة وخمسة وأربعين دقيقة", "0:39" -> "تسعة وتلاتين تانية".
	Digits were glued together by the voice ("6 و 30" heard as "ستة وتلاتين"), so
	the numbers are written as words here. Only times are treated this way.
	"""
	try:
		first = int(match.group(1))
		second = int(match.group(2))
	except (TypeError, ValueError):
		return match.group(0)
	if second > 59:
		return match.group(0)
	try:
		# Group 3 is the Arabic marker (ص/م) and group 4 the English one.
		marker = (match.group(3) or match.group(4) or "").strip()
	except IndexError:
		marker = ""
	if marker in ("ص",) or marker[:1].lower() == "a":
		suffix = " صباحاً"
	elif marker in ("م",) or marker[:1].lower() == "p":
		suffix = " مساءً"
	else:
		suffix = ""
	before = match.string[max(0, match.start() - 12):match.start()]
	saidHourWord = "الساعة" in before or "الساعه" in before
	# A two-digit 00 hour is how a 24-hour clock writes midnight, so "00:05" is
	# a time; a single 0 is how a length is written, so "0:39" stays seconds.
	rawHour = match.group(1) or ""
	midnight = len(rawHour) == 2 and first == 0
	# An hour above zero is always a clock; only 0:xx is a length, so "6:13"
	# is said as a time and "0:39" as seconds.
	isClock = bool(marker) or saidHourWord or first > 0 or midnight
	if midnight and not suffix:
		# Nothing in the text says which half of the day, and midnight is one.
		suffix = " بالليل"
	if not isClock:
		# A length: minutes and seconds.
		if first == 0:
			if second == 0:
				return " صفر تانية "
			return " %s " % _secondsWord(second)
		if second == 0:
			return " %s " % _minutesWord(first)
		return " %s و%s " % (_arabicNumber(first), _secondsWord(second))
	# A clock.
	if first == 0:
		first = 12
	hourWord = _arabicNumber(first)
	if second == 0:
		if saidHourWord:
			return " %s%s " % (hourWord, suffix)
		return " الساعة %s%s " % (hourWord, suffix)
	if second == 1:
		# "تمانية ودقيقة واحدة" says "one" twice; the user wants "تمانية ودقيقة".
		return " %s ودقيقة%s " % (hourWord, suffix)
	return " %s و%s%s " % (hourWord, _minutesWord(second), suffix)


def _normalizeForVoice(text):
	"""Turn what the voice cannot read into what it can.

	Arabic-Indic digits and symbols like % make the voice return no audio, so a
	number would simply disappear from the sentence.
	"""
	if not text:
		return text
	before = text
	text = text.translate(_ARABIC_DIGITS)
	# 0:39 is a length, not a clock: say "39 seconds" instead of letting the
	# phonemizer turn it into something that sounds like 12:39.
	text = _TIME_RE.sub(_sayTime, text)
	# Decimals after times: "1.0" must keep its zero, and a version such as
	# "v1.0" must not make the whole phrase unpronounceable.
	text = _DECIMAL_RE.sub(_sayDecimal, text)
	for symbol, word in _SYMBOL_WORDS:
		if symbol in text:
			text = text.replace(symbol, word)
	text = " ".join(text.split())
	if text != before:
		_hakaLog("text: normalized %r -> %r" % (before[:40], text[:40]))
	return text


#: The user's own pronunciation dictionary: a word and how it should be said.
#: The voice manager writes it; the driver reads it on its own so the two stay
#: independent.
def dictionaryPath():
	base = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "nvda", "alhakawati")
	return os.path.join(base, "dictionary.json")


_DICTIONARY_CACHE = {"stamp": None, "rules": []}

_ARABIC_OR_WORD = "\\w\\u0621-\\u064A\\u0660-\\u0669\\u0671-\\u06D3"


def loadDictionary():
	"""The rules as (word, replacement), longest word first. Never raises."""
	path = dictionaryPath()
	try:
		stamp = os.path.getmtime(path)
	except OSError:
		_DICTIONARY_CACHE["stamp"] = None
		_DICTIONARY_CACHE["rules"] = []
		return []
	if _DICTIONARY_CACHE["stamp"] == stamp:
		return _DICTIONARY_CACHE["rules"]
	rules = []
	try:
		with open(path, "r", encoding="utf-8") as handle:
			data = json.load(handle)
		for entry in data.get("words") or []:
			if not isinstance(entry, dict):
				continue
			source = str(entry.get("from") or "").strip()
			target = entry.get("to")
			if source and isinstance(target, str):
				rules.append((source, target))
		_hakaLog("dict: %d words loaded from %s" % (len(rules), path))
	except Exception:
		_hakaLog("FAILED: dict: could not read %s, carrying on without it" % path, _sys.exc_info()[1])
		rules = []
	# The longest word is replaced first, so "عبد الرحمن" wins over "عبد".
	rules.sort(key=lambda pair: len(pair[0]), reverse=True)
	_DICTIONARY_CACHE["stamp"] = stamp
	_DICTIONARY_CACHE["rules"] = rules
	return rules


def _applyDictionary(text):
	"""Replace the user's words, whole words only, leaving punctuation alone.

	One pass with a single pattern: a word that has just been replaced is never
	looked at again, so "عبد الرحمن" cannot become "عبده الرحمان".
	"""
	if not text:
		return text
	rules = loadDictionary()
	if not rules:
		return text
	table = {}
	for source, target in rules:
		table.setdefault(source, target)
	# loadDictionary() sorted the words longest first, so the longer word wins.
	alternation = "|".join(re.escape(word) for word in table)
	pattern = "(?<![%s])(?:%s)(?![%s])" % (_ARABIC_OR_WORD, alternation, _ARABIC_OR_WORD)
	try:
		text, replaced = re.subn(pattern, lambda match: table.get(match.group(0), match.group(0)), text)
	except Exception:
		_hakaLog("FAILED: dict: the rules could not be applied", _sys.exc_info()[1])
		return text
	if replaced:
		_hakaLog("dict: %d word(s) replaced" % replaced)
	return text


#: Make the harakat a reader typed reach the sound (tanween, «الله» with
#: diacritics). Measured; see _fixDiacritics below. Undiacritized text is never
#: touched, so nothing that works today can change.
EGY_DIACRITICS_FIX = True

#: The front end reads the harakat it is given but drops a final tanween:
#: "رَحْمَةٌ" came out "r a ħ m a" and "كِتَابٌ" came out "k i k aː b", with the
#: -un simply gone. Written out as a vowel plus a sukun'd ن the same words come
#: out "r a ħ m a t u n" and "k i t aː b u n", which is how they are read aloud.
_TANWEEN = {
	"\u064c": "\u064f\u0646\u0652",   # ٌ  -> ُنْ
	"\u064d": "\u0650\u0646\u0652",   # ٍ  -> ِنْ
	"\u064b": "\u064e\u0646\u0652",   # ً  -> َنْ
}

#: «الله» carries a shadda, and the front end breaks it when a haraka is
#: written: "اللَّه" alone came out "ʔ i l l a" - the ه vanished and the word
#: sounded like «إلّا». The same word with its diacritics removed comes out
#: "ʔ a l l aː h". The letters are compared with the diacritics stripped, so
#: both orders a keyboard can produce (fatha then shadda, or shadda then fatha)
#: are caught, and only the form with no final haraka is rewritten: with a
#: final kasra the front end already keeps the ه.
_ALLAH_LETTERS = "\u0627\u0644\u0644\u0647"
_FINAL_HARAKA = "\u064f\u0650"          # damma, kasra

#: A word is left alone when it carries no haraka at all, so undiacritized text
#: reaches the front end byte for byte as before.
_WORD_RE = re.compile(r"[^\s]+")


def _fixDiacritics(text):
	"""Make the diacritics a reader typed actually reach the sound.

	Only the rules that were measured to change the result are here. The shadda
	needs none (the front end already doubles the consonant: دَبّة and دبة both
	come out "d a b b a"), the sun letters and the dagger alif are already right
	(الرَّحْمَٰنِ comes out "ʔ i r r a ħ m aː n i"), and a stem long vowel before
	ـِينَ is dropped by the front end whatever the spelling, which no text rule
	can repair - see NEXT-FIXES.txt.
	"""
	if not text or not _hasDiacritics(text):
		return text
	out = []
	for word in _WORD_RE.findall(text):
		if not _hasDiacritics(word):
			out.append(word)
			continue
		fixed = word
		if (
			_stripDiacritics(fixed) == _ALLAH_LETTERS
			and not fixed.endswith(tuple(_FINAL_HARAKA))
		):
			fixed = _ALLAH_LETTERS
		else:
			expanded = []
			for position, char in enumerate(fixed):
				replacement = _TANWEEN.get(char)
				followedByAlef = fixed[position + 1:position + 2] == "\u0627"
				if replacement and not (char == "\u064b" and followedByAlef):
					# كِتَابًا writes the fathatan before its alef, and that
					# spelling already reads correctly; expanding it lost the
					# long vowel ("k i t a b a n a" instead of "k i t aː b a n").
					expanded.append(replacement)
				else:
					expanded.append(char)
			fixed = "".join(expanded)
		out.append(fixed)
	changed = " ".join(out)
	if changed != text:
		_hakaLog("diacritics: %r -> %r" % (text[:40], changed[:40]))
	return changed


def _prepareText(text, useDictionary=True):
	"""Everything the text needs before it becomes phonemes."""
	text = _stripEmoji(text)
	if useDictionary:
		text = _applyDictionary(text)
	if EGY_DIACRITICS_FIX:
		text = _fixDiacritics(text)
	return _normalizeForVoice(text)


#: How each Arabic letter is said when it stands on its own. The phonemizer
#: names a letter with a whole phrase ("همزة على الألف") and the voice keeps only
#: one word of it, so every letter sounded like "ألف". Saying the name in short
#: pieces, one model call each, keeps all of it.
LETTER_NAMES = {
	"ا": ["ألف"],
	"أ": ["همزة", "على", "الألف"],
	"إ": ["همزة", "تحت", "الألف"],
	"آ": ["ألف", "ممدودة"],
	"ب": ["باء"],
	"ت": ["تاء"],
	# ث and ذ come back silent when the name ends in a glottal stop, so the
	# open form is used, which the voice does say.
	"ث": ["ثا"],
	"ج": ["جيم"],
	"ح": ["حاء"],
	"خ": ["خاء"],
	"د": ["دال"],
	"ذ": ["ذا"],
	"ر": ["راء"],
	"ز": ["زاي"],
	"س": ["سين"],
	"ش": ["شين"],
	"ص": ["صاد"],
	"ض": ["ضاد"],
	"ط": ["طاء"],
	"ظ": ["ظاء"],
	"ع": ["عين"],
	"غ": ["غين"],
	"ف": ["فاء"],
	"ق": ["قاف"],
	"ك": ["كاف"],
	"ل": ["لام"],
	"م": ["ميم"],
	"ن": ["نون"],
	"ه": ["هاء"],
	"و": ["واو"],
	"ي": ["ياء"],
	"ى": ["ألف", "مقصورة"],
	"ة": ["تاء", "مربوطة"],
	"ء": ["همزة"],
	"ؤ": ["همزة", "على", "الواو"],
	"ئ": ["همزة", "على", "الياء"],
	"لا": ["لام", "ألف"],
}


#: Arabic diacritics (harakat, tanween, shadda, sukun, dagger alif and the
#: hamza seats). A lone letter carrying one of these is refused outright by the
#: voice, so the fallback below can try the same text without them.
_DIACRITICS = "\u064b\u064c\u064d\u064e\u064f\u0650\u0651\u0652\u0653\u0654\u0655\u0670"


def _hasDiacritics(text):
	"""True when the text carries any Arabic diacritic."""
	return any(char in _DIACRITICS for char in text or "")


def _stripDiacritics(text):
	"""The same text with every Arabic diacritic removed."""
	if not text:
		return text
	return "".join(char for char in text if char not in _DIACRITICS)


#: How each Arabic diacritic is said when the user lands on it on its own.
#: The voice says all of these names, so the same one-piece mechanism as a
#: letter name is used: a lone haraka used to be dropped in silence.
DIACRITIC_NAMES = {
	"\u064e": ["فتحة"],
	"\u064f": ["ضمة"],
	"\u0650": ["كسرة"],
	"\u0652": ["سكون"],
	"\u0651": ["شدة"],
	"\u064b": ["تنوين فتح"],
	"\u064c": ["تنوين ضم"],
	"\u064d": ["تنوين كسر"],
	"\u0670": ["ألف خنجرية"],
	"\u0653": ["مدة"],
	"\u0654": ["همزة فوق"],
	"\u0655": ["همزة تحت"],
}


def _letterNamePieces(text):
	"""The spoken name of a lone Arabic letter, as separate pieces."""
	stripped = text.strip()
	# A diacritic on its own is said by its name, exactly like a letter.
	pieces = DIACRITIC_NAMES.get(stripped)
	if pieces:
		_hakaLog("text: the diacritic %r is said as %s" % (stripped, " / ".join(pieces)))
		return list(pieces)
	# The table holds single letters and "لا", which is two characters.
	pieces = LETTER_NAMES.get(stripped)
	if pieces:
		_hakaLog("text: the letter %r is said as %s" % (stripped, " / ".join(pieces)))
		return list(pieces)
	return None


def _trimSilence(pcm, rate, keepMs=15, threshold=300):
	"""Cut the silence the model puts before and after a piece.

	Only the edges. A pause inside the sentence is the model's prosody and is
	handled by the pause map in the engine, never here. Never raises, and keeps
	a few milliseconds so a word does not start or end clipped.
	"""
	if not pcm or len(pcm) < 8:
		return pcm
	try:
		import array

		samples = array.array("h")
		samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
		if not samples:
			return pcm
		peak = max(max(samples), -min(samples)) or 1
		limit = max(threshold, int(peak * 0.01))
		start = 0
		while start < len(samples) and abs(samples[start]) < limit:
			start += 1
		end = len(samples)
		while end > start and abs(samples[end - 1]) < limit:
			end -= 1
		if start >= end:
			return pcm
		pad = int(rate * keepMs / 1000.0)
		start = max(0, start - pad)
		end = min(len(samples), end + pad)
		if start == 0 and end == len(samples):
			return pcm
		return samples[start:end].tobytes()
	except Exception:
		return pcm


def _plainPieceFor(preparedPieces, plainPieces, preparedIndex):
	"""The piece of the un-dictionaried text that holds the words of this piece.

	The position is not enough. A dictionary word can be replaced by a much
	longer text, which changes how many pieces the sentence is cut into: the
	failing piece can then sit at a position the plain text does not have, and
	the fallback would say the start of the sentence a second time. The words
	are matched instead, so the fallback says the same words.
	"""
	if not plainPieces:
		return ""
	if not preparedPieces or preparedIndex >= len(preparedPieces):
		return plainPieces[0]
	preparedWords = []
	preparedOwner = []
	for position, piece in enumerate(preparedPieces):
		for word in piece.split():
			preparedWords.append(word)
			preparedOwner.append(position)
	plainWords = []
	plainOwner = []
	for position, piece in enumerate(plainPieces):
		for word in piece.split():
			plainWords.append(word)
			plainOwner.append(position)
	if not preparedWords or not plainWords:
		return plainPieces[min(preparedIndex, len(plainPieces) - 1)]
	try:
		firstWord = preparedOwner.index(preparedIndex)
	except ValueError:
		return plainPieces[min(preparedIndex, len(plainPieces) - 1)]
	plainWord = None
	try:
		import difflib

		matcher = difflib.SequenceMatcher(None, preparedWords, plainWords, autojunk=False)
		for tag, i1, i2, j1, j2 in matcher.get_opcodes():
			if not (i1 <= firstWord < i2):
				continue
			plainWord = j1 if tag != "equal" else j1 + (firstWord - i1)
			break
	except Exception:
		plainWord = None
	if plainWord is None:
		plainWord = min(firstWord, len(plainWords) - 1)
	return plainPieces[plainOwner[min(plainWord, len(plainOwner) - 1)]]


def _splitText(text, useDictionary=True):
	"""Split text into speakable chunks at sentence punctuation."""
	text = _prepareText(text, useDictionary=useDictionary).strip()
	if not text:
		return []
	letterPieces = _letterNamePieces(text)
	if letterPieces:
		return letterPieces
	if len(text) <= MAX_CHUNK:
		return [text]
	chunks = []
	current = []
	length = 0
	for char in text:
		current.append(char)
		length += 1
		if char in _PUNCTUATION_BREAKS and length >= 20:
			chunks.append("".join(current).strip())
			current = []
			length = 0
		elif length >= MAX_CHUNK and char == " ":
			chunks.append("".join(current).strip())
			current = []
			length = 0
		elif length >= MAX_CHUNK:
			# A URL or any run without spaces would otherwise be one giant
			# piece: cut it so the first audio starts quickly and cancel works.
			chunks.append("".join(current).strip())
			current = []
			length = 0
	if current:
		chunks.append("".join(current).strip())
	return [chunk for chunk in chunks if chunk]


def _mergeForward(pieces, index):
	"""This piece said together with the one after it, and the next index."""
	if index + 1 < len(pieces):
		return pieces[index] + " " + pieces[index + 1], index + 2
	return None, index + 1


def _scaleVolume(data, percent):
	if percent >= 100:
		return data
	if percent <= 0:
		return b"\x00" * len(data)
	if not data:
		return data
	try:
		import numpy
	except Exception:
		_hakaLog("volume: numpy is not importable, the audio is left as it is")
		return data
	try:
		samples = numpy.frombuffer(data[: len(data) - (len(data) % 2)], dtype=numpy.int16)
		scaled = samples.astype(numpy.float32) * (percent / 100.0)
		return numpy.clip(scaled, -32768, 32767).astype(numpy.int16).tobytes()
	except Exception:
		_hakaLog("FAILED: volume: could not scale the audio", _sys.exc_info()[1])
		return data




_engines = {}
_enginesLock = threading.Lock()









class SynthDriver(_BaseSynthDriver):
	name = "piperArabic"
	description = "الحكواتي (صوت عربي عصري)"

	supportedSettings = (
		_BaseSynthDriver.VoiceSetting(),
		_BaseSynthDriver.RateSetting(),
		_BaseSynthDriver.PitchSetting(),
		_BaseSynthDriver.VolumeSetting(),
		EMPHATIC_SETTING,
		WASL_SETTING,
		QAF_SETTING,
		PAUSE_SETTING,
	)
	supportedCommands = frozenset(
		command for command in (IndexCommand, BreakCommand, LangChangeCommand) if command is not None
	)
	supportedNotifications = frozenset({synthIndexReached, synthDoneSpeaking})

	@classmethod
	def check(cls):
		"""Always offered in NVDA's synthesizer list while the add-on is installed.

		A voice that is not installed yet must not hide the synthesizer: the
		user would have no way to find it. Loading it without a voice reports
		a clear error instead of failing silently.
		"""
		# The voice only appears in NVDA's synthesizer list when it can really
		# speak. A listed but silent voice leaves a blind user with no speech
		# and no explanation; NVDA's own voice stays in charge until the pack
		# is installed, and the add-on's menu still works to download it.
		return egyptianReady()

	def __init__(self):
		"""NVDA calls this when the voice is picked, and it must never raise.

		Anything that goes wrong here is logged and the driver carries on in a
		safe state: it stays silent rather than borrowing another voice, and
		hands the voice back to NVDA after two phrases without audio.
		"""
		for attempt in (1, 2):
			try:
				self._startDriver()
				return
			except Exception:
				# Mahmoud's report: the first pick in NVDA's list failed and the
				# second one worked. So a start that fails once gets one more go
				# before anything is said to the user.
				_hakaLog("FAILED: attempt %d to start the driver failed" % attempt, _sys.exc_info()[1])
				self._shutdown = True
		_hakaLog("FAILED: the driver could not be started")
		self._becomeSafe()

	def _becomeSafe(self):
		"""The last resort state: no engine, so nothing is said until it works."""
		for name, value in (
			("_rate", 50),
			("_pitch", 50),
			("_volume", 100),
			("_voiceId", VOICES[0]["id"]),
			("_engine", None),
			("_generation", 0),
			("_shutdown", False),
			("_pendingBytes", 0),
			("_idleTimer", None),
			("_player", None),
			("_readyReason", "load-error"),
			("_readyDetail", "the driver could not start"),
			("_lastEnsure", 0.0),
			("_noticeAt", 0.0),
			("_engineVoice", None),
			("_warming", False),
		):
			try:
				setattr(self, name, value)
			except Exception:
				pass
		try:
			if getattr(self, "_queue", None) is None:
				self._queue = queue.Queue()
			self._worker = threading.Thread(target=self._workerLoop, name="piperArabicWorker", daemon=True)
			self._worker.start()
		except Exception:
			_hakaLog("FAILED: the safe fallback could not start its worker", _sys.exc_info()[1])

	def _startDriver(self):
		# Defaults first: NVDA may apply saved settings while initialising.
		self._rate = 50
		self._pitch = 50
		self._volume = 100
		self._voiceId = VOICES[0]["id"]
		self._engine = None
		self._generation = 0
		self._shutdown = False
		self._pendingBytes = 0
		self._idleTimer = None
		self._queue = queue.Queue()
		self._readyReason = "unknown"
		self._readyDetail = ""
		self._lastEnsure = 0.0
		self._noticeAt = 0.0
		self._player = None
		self._engineVoice = None
		self._warming = False
		# Nothing below may raise. NVDA turns any exception here into
		# "Could not load the piperArabic synthesizer" and drops back to the old
		# voice, which leaves the user with no way back to this synthesizer.
		_hakaLog("load: 1/6 the voice was picked in NVDA's list, loading the driver")
		try:
			super().__init__()
			_hakaLog("load: 2/6 NVDA base class ok")
		except Exception:
			_hakaLog("FAILED: load 2/6 (the NVDA base class refused the driver), carrying on", _sys.exc_info()[1])
		try:
			self._player = self._createPlayer()
			_hakaLog("load: 3/6 audio player ok")
		except Exception:
			_hakaLog("FAILED: load 3/6 (could not open the audio output), carrying on", _sys.exc_info()[1])
		try:
			self._worker = threading.Thread(target=self._workerLoop, name="piperArabicWorker", daemon=True)
			self._worker.start()
			_hakaLog("load: 4/6 worker thread started")
		except Exception:
			_hakaLog("FAILED: load 4/6 (could not start the worker thread), carrying on", _sys.exc_info()[1])
		try:
			# A disk check only. The engine itself is started on a background
			# thread: doing it here made the first pick in NVDA's list slow and
			# sometimes fail, while the second pick (everything warm) worked.
			ok, reason, detail = readiness()
			self._readyReason = reason
			self._readyDetail = detail
			_hakaLog("load: 5/6 pack on disk: %s (%s) %s" % (ok, reason, detail))
		except Exception:
			_hakaLog("FAILED: load 5/6 (reading the pack state), carrying on", _sys.exc_info()[1])
		try:
			self._warmInBackground()
			_hakaLog("load: 6/6 the engine is starting in the background, the character cache follows")
		except Exception:
			_hakaLog("FAILED: load 6/6 (background start), carrying on", _sys.exc_info()[1])

	def _voiceUsable(self, voiceId):
		"""True when this voice has everything it needs on disk."""
		return egyptianReady()

	def _buildEngine(self, voiceId):
		"""The Egyptian engine for one voice, or raise with the reason."""
		info = voiceInfo(voiceId)
		engine = getEgyptianEngine(info.get("voiceIndex", 0))
		engine.load()
		engine.emphaticLong = self._get_emphaticLong()
		engine.waslHamza = self._get_waslHamza()
		engine.keepQaf = self._get_keepQaf()
		engine.pauseScale = self._get_pauseScale() / 100.0
		# NVDA applies the saved rate before the engine exists, so the speed
		# has to be handed over here or the voice starts at 1.0 every time.
		engine.lengthScale = self._lengthScale()
		return engine

	def _ensureEngine(self, force=False):
		"""Get a working engine, or record why there is none. Never raises."""
		if self._engine is not None and getattr(self, "_engineVoice", None) == self._voiceId:
			return True
		now = time.time()
		if not force and (now - self._lastEnsure) < 5.0:
			return False
		self._lastEnsure = now
		try:
			ok, reason, detail = readiness()
			self._readyReason = reason
			self._readyDetail = detail
			if not ok:
				_hakaLog("load: not ready (%s): %s" % (reason, detail))
				return False
			voiceId = self._voiceId
			if not self._voiceUsable(voiceId):
				installed = installedVoices()
				if not installed:
					self._readyReason = "no-voice"
					self._readyDetail = "no voice is installed"
					_hakaLog("load: not ready (no-voice): no voice file was found")
					return False
				voiceId = installed[0]["id"]
				_hakaLog("load: %s is not installed, using %s instead" % (self._voiceId, voiceId))
			lastDetail = ""
			# Two goes: the very first start on a machine can fail once while
			# the audio and the model come up, and the next one works.
			for attempt in (1, 2):
				try:
					_hakaLog("load: building the engine for %s (attempt %d)" % (voiceId, attempt))
					engine = self._buildEngine(voiceId)
					_hakaLog("load: asking the engine to speak a test word")
					if engine.synthesize("جاهز"):
						self._engine = engine
						self._engineVoice = voiceId
						self._voiceId = voiceId
						self._readyReason = "ok"
						# The voice is back: the phrases it missed before are not
						# held against it, and the give-up clock starts over.
						self._silentPhrases = 0
						self._silentSince = None
						self._readyDetail = voiceInfo(voiceId).get("model") or "egyptian pack"
						self._restartPlayer()
						_hakaLog("load: the engine spoke the test word, the voice is ready (%s, %d Hz)" % (
							voiceId, self._sampleRate(),
						))
						return True
					lastDetail = getattr(engine, "lastError", "") or "the engine returned no audio"
					_hakaLog("load: attempt %d produced no audio: %s" % (attempt, lastDetail))
				except Exception:
					lastDetail = str(_sys.exc_info()[1])
					_hakaLog("FAILED: load: attempt %d could not build the engine" % attempt, _sys.exc_info()[1])
				if attempt == 1:
					time.sleep(0.25)
			self._readyReason = "engine-failed"
			self._readyDetail = lastDetail
			_hakaLog("load: not ready (engine-failed): %s" % lastDetail)
			return False
		except Exception:
			error = _sys.exc_info()[1]
			self._readyReason = "load-error"
			self._readyDetail = str(error)
			_hakaLog("FAILED: load: _ensureEngine raised", error)
			return False

	def _warmInBackground(self):
		"""Start the engine off NVDA's own thread, once at a time."""
		if getattr(self, "_warming", False):
			return
		self._warming = True

		def work():
			try:
				time.sleep(0.1)
				self._ensureEngine(force=True)
			except Exception:
				_hakaLog("FAILED: warm: the background start failed", _sys.exc_info()[1])
			finally:
				self._warming = False

		try:
			threading.Thread(target=work, name="piperArabicWarm", daemon=True).start()
		except Exception:
			self._warming = False
			_hakaLog("FAILED: warm: could not start the thread", _sys.exc_info()[1])

	def _handBackToNvda(self):
		"""Ask NVDA for another voice, on its own thread, so the user hears it.

		setSynth(None) is not a way back: it drops the current synthesizer and
		puts nothing in its place, so NVDA would be left with no voice at all
		and the setting would still name this one. A fallback voice does what
		the user needs: NVDA announces the change out loud, and the user's own
		choice stays in the settings for the next start. Never raises.
		"""
		if getattr(self, "_handedBack", False):
			return False
		self._handedBack = True

		def switch():
			try:
				import synthDriverHandler

				# The next voice NVDA has, as a fallback.
				if synthDriverHandler.findAndSetNextSynth(self.name):
					_hakaLog("speak: NVDA was asked for its next voice")
					return
				# Nothing left in its list: ask for eSpeak by name.
				if synthDriverHandler.setSynth("espeak", isFallback=True):
					_hakaLog("speak: NVDA fell back to eSpeak")
					return
				_hakaLog("FAILED: speak: NVDA had no other voice to fall back to")
			except Exception:
				_hakaLog("FAILED: speak: the voice could not be handed back", _sys.exc_info()[1])

		try:
			import wx

			# NVDA's own voice is switched on its main thread, never on the
			# worker thread that found the problem.
			wx.CallAfter(switch)
			return True
		except Exception:
			_hakaLog("FAILED: speak: could not ask NVDA to switch voices", _sys.exc_info()[1])
			return False

	def _announceNotReady(self):
		"""Say, in Arabic, why the voice cannot speak yet. Never raises."""
		if getattr(self, "_noticeBusy", False):
			return
		self._noticeBusy = True
		message = self._notReadyMessage()

		def announce():
			try:
				import ui

				ui.message(message)
			except Exception:
				_hakaLog("FAILED: not-ready message could not be said", _sys.exc_info()[1])
			finally:
				self._noticeBusy = False

		try:
			import wx

			wx.CallAfter(announce)
		except Exception:
			self._noticeBusy = False
			_hakaLog("FAILED: not-ready message could not be queued", _sys.exc_info()[1])

	def _notReadyMessage(self):
		"""What to say, in Arabic, when the voice cannot speak yet."""
		reason = getattr(self, "_readyReason", "unknown")
		if reason == "no-voice":
			return (
				"الحكواتي مش جاهز: مفيش صوت متثبت على الجهاز. "
				"افتح قائمة NVDA، الحكواتي، إدارة الأصوات، ونزّل الصوت المصري. "
				"هشتغل لوحده أول ما التنزيل يخلص."
			)
		if reason == "engine-missing":
			return (
				"الحكواتي مش جاهز: ملفات الصوت المصري ناقصة. "
				"افتح قائمة NVDA، الحكواتي، إدارة الأصوات، ونزّل الشحنة المصرية تاني."
			)
		if reason == "engine-failed":
			return (
				"الحكواتي مش جاهز: الصوت موجود بس مش بينطق. "
				"التفاصيل في ملف haka-debug.log."
			)
		return "الحكواتي مش جاهز. راجع قائمة NVDA، الحكواتي، حالة المحرك."


	# ----- dialect -----

	def _getAvailableVoices(self):
		"""NVDA asks for this while loading: it must never raise."""
		voices = OrderedDict()
		try:
			for voice in availableVoices():
				voices[voice["id"]] = VoiceInfo(voice["id"], voice["name"], voice.get("language") or "ar")
		except Exception:
			_hakaLog("FAILED: voice: could not build the voice list", _sys.exc_info()[1])
		if not voices:
			entry = VOICES[0]
			voices[entry["id"]] = VoiceInfo(entry["id"], entry["name"], entry.get("language") or "ar")
		_hakaLog("voices: NVDA asked for the voice list, offering %s" % ", ".join(voices))
		return voices

	def _get_voice(self):
		return getattr(self, "_voiceId", VOICES[0]["id"])

	def _set_voice(self, voiceId):
		"""Switch dialect. Never raises, and never ignores a request silently."""
		_hakaLog("voice: NVDA asked for %r (currently %r)" % (voiceId, getattr(self, "_voiceId", None)))
		try:
			requested = voiceId
			known = [voice["id"] for voice in allVoices()]
			offered = [voice["id"] for voice in availableVoices()]
			if voiceId not in known:
				# NVDA normally sends the id, but a display name or a padded id
				# would otherwise be turned into the default voice and the change
				# would look like it did nothing at all.
				text = str(voiceId or "").strip()
				match = [
					voice["id"] for voice in allVoices()
					if voice["id"].lower() == text.lower() or voice.get("name") == text
				]
				if match:
					voiceId = match[0]
					_hakaLog("voice: %r means %r" % (requested, voiceId))
				else:
					_hakaLog(
						"FAILED: voice: %r is not a voice this add-on knows (known: %s)"
						% (requested, ", ".join(known))
					)
					return
			if voiceId not in offered:
				_hakaLog(
					"FAILED: voice: %s is not installed on this machine (offered: %s)"
					% (voiceId, ", ".join(offered))
				)
				return
			if voiceId == getattr(self, "_voiceId", None) and self._engine is not None:
				_hakaLog("voice: %s is already the one speaking" % voiceId)
				return
			previous = getattr(self, "_voiceId", None)
			# Never build here: NVDA applies the saved voice on its own thread
			# while the dialog closes. The engine follows in the background and
			# the first phrase waits for it.
			# The worker may be between phrases: bumping the generation makes it
			# stop before it touches an engine that is about to disappear.
			self._generation += 1
			self._voiceId = voiceId
			self._engine = None
			self._engineVoice = None
			self._readyReason = "warming"
			self._readyDetail = ""
			self._restartPlayer()
			self._warmInBackground()
			_hakaLog("voice: switched from %s to %s (%d Hz), engine starting in the background" % (
				previous, voiceId, self._sampleRate(),
			))
		except Exception:
			_hakaLog("FAILED: voice: could not switch to %r" % (voiceId,), _sys.exc_info()[1])


	def _get_language(self):
		try:
			return voiceInfo(self._get_voice()).get("language") or "ar"
		except Exception:
			return "ar"

	# ----- other settings -----

	def _speedFactor(self):
		"""How fast the voice speaks: 0.5x to 3x, with 50 as the natural 1x."""
		rate = max(0, min(100, int(getattr(self, "_rate", 50))))
		if rate <= 50:
			return 0.5 + (rate / 50.0) * 0.5
		return 1.0 + ((rate - 50) / 50.0) * 2.0

	def _lengthScale(self):
		# The model always runs at its own speed; this is the stretch factor
		# handed to the engine, which is 1 / speed.
		return 1.0 / self._speedFactor()

	def _pitchFactor(self):
		"""Pitch 50 is the natural voice; 0 is an octave down, 100 an octave up."""
		pitch = getattr(self, "_pitch", 50)
		return 0.5 * (2.0 ** (pitch / 50.0))

	def _warmEngineSoon(self):
		"""Pay the model-load cost in the background after a settings change."""
		def warm():
			try:
				time.sleep(0.15)
				if self._shutdown:
					return
				if self._engine is None:
					self._warmInBackground()
					return
				started = time.time()
				self._engine.synthesizeStretched("جاهز")
				_hakaLog("warm: engine ready again in %.0f ms" % ((time.time() - started) * 1000.0))
			except Exception:
				_hakaLog("warm: failed", _sys.exc_info()[1])

		threading.Thread(target=warm, name="piperArabicWarm", daemon=True).start()

	def _sampleRate(self):
		"""The rate of the engine in use: the Egyptian pack is 24000, piper 22050."""
		return int(getattr(self._engine, "sampleRate", SAMPLE_RATE))

	def _createPlayer(self):
		"""One player at the pitch-shifted rate.

		Piper is asked for a longer/shorter take (length_scale times the pitch
		factor) and the player runs at the matching rate, so the speed stays
		where the rate setting put it and only the pitch moves.
		"""
		rate = int(self._sampleRate() * self._pitchFactor())
		return nvwave.WavePlayer(
			channels=1,
			samplesPerSec=max(8000, min(96000, rate)),
			bitsPerSample=16,
			outputDevice=config.conf["audio"]["outputDevice"],
			wantDucking=False,
		)

	def _restartPlayer(self):
		oldPlayer = getattr(self, "_player", None)
		try:
			self._player = self._createPlayer()
		except Exception:
			log.debugWarning("الحكواتي: could not restart the player", exc_info=True)
			return
		if oldPlayer is not None:
			try:
				oldPlayer.close()
			except Exception:
				pass

	def _get_pitch(self):
		return getattr(self, "_pitch", 50)

	def _set_pitch(self, value):
		value = max(0, min(100, int(value)))
		if value == getattr(self, "_pitch", None):
			return
		self._pitch = value
		try:
			if self._engine is not None:
				# Pitch is the player's sample rate, not the engine's stretch.
				self._engine.lengthScale = self._lengthScale()
		except Exception:
			_hakaLog("FAILED: pitch: could not set the engine speed", _sys.exc_info()[1])
		self._restartPlayer()
		self._warmEngineSoon()
		_hakaLog("pitch: set to %d (factor %.2f, player %d Hz)" % (
			value, self._pitchFactor(), int(SAMPLE_RATE * self._pitchFactor()),
		))


	def _get_rate(self):
		return getattr(self, "_rate", 50)

	def _set_rate(self, value):
		value = max(0, min(100, int(value)))
		if value == getattr(self, "_rate", None):
			return
		self._rate = value
		try:
			if self._engine is not None:
				self._engine.lengthScale = self._lengthScale()
		except Exception:
			_hakaLog("FAILED: rate: could not set the engine speed", _sys.exc_info()[1])
		self._warmEngineSoon()


	def _get_pauseScale(self):
		return int(getattr(self, "_pauseScale", 100))

	def _set_pauseScale(self, value):
		# NVDA may hand back the saved string from an older file.
		try:
			value = int(round(float(value)))
		except (TypeError, ValueError):
			return
		value = max(0, min(150, value))
		if value == getattr(self, "_pauseScale", None):
			return
		self._pauseScale = value
		try:
			if self._engine is not None:
				self._engine.pauseScale = value / 100.0
		except Exception:
			_hakaLog("FAILED: could not hand the pause length to the engine", _sys.exc_info()[1])

	def _get_emphaticLong(self):
		return bool(getattr(self, "_emphaticLong", True))

	def _set_emphaticLong(self, value):
		# NVDA may hand back the saved string "True"/"False" from an older file.
		if isinstance(value, str):
			value = value.strip().lower() in ("true", "1", "yes")
		value = bool(value)
		if value == getattr(self, "_emphaticLong", None):
			return
		self._emphaticLong = value
		try:
			if self._engine is not None:
				self._engine.emphaticLong = value
		except Exception:
			_hakaLog("FAILED: emphatic: could not pass the setting to the engine", _sys.exc_info()[1])
		_hakaLog("emphatic: long vowel set to %s" % (value,))

	def _get_waslHamza(self):
		return bool(getattr(self, "_waslHamza", True))

	def _set_waslHamza(self, value):
		# NVDA may hand back the saved string "True"/"False" from an older file.
		if isinstance(value, str):
			value = value.strip().lower() in ("true", "1", "yes")
		value = bool(value)
		if value == getattr(self, "_waslHamza", None):
			return
		self._waslHamza = value
		try:
			if self._engine is not None:
				self._engine.waslHamza = value
		except Exception:
			_hakaLog("FAILED: wasl: could not pass the setting to the engine", _sys.exc_info()[1])
		_hakaLog("wasl: the wasl glottal stop is %s" % ("dropped" if value else "kept",))

	def _get_keepQaf(self):
		return bool(getattr(self, "_keepQaf", True))

	def _set_keepQaf(self, value):
		if isinstance(value, str):
			value = value.strip().lower() in ("true", "1", "yes")
		value = bool(value)
		if value == getattr(self, "_keepQaf", None):
			return
		self._keepQaf = value
		try:
			if self._engine is not None:
				self._engine.keepQaf = value
		except Exception:
			_hakaLog("FAILED: qaf: could not pass the setting to the engine", _sys.exc_info()[1])
		_hakaLog("qaf: the qaf is %s" % ("kept" if value else "read as a glottal stop",))

	def _get_volume(self):
		return getattr(self, "_volume", 100)
	def _set_volume(self, value):
		self._volume = max(0, min(100, int(value)))

	# ----- speech -----

	def _parse(self, speechSequence):
		segments = []
		buffer = []
		language = [None]

		def flush():
			if buffer:
				text = " ".join(buffer).strip()
				del buffer[:]
				if text:
					segments.append(("text", text, language[0]))

		for item in speechSequence:
			if isinstance(item, str):
				buffer.append(item)
			elif LangChangeCommand is not None and isinstance(item, LangChangeCommand):
				flush()
				language[0] = getattr(item, "lang", None)
			elif isinstance(item, IndexCommand):
				flush()
				segments.append(("index", item.index))
			elif isinstance(item, BreakCommand):
				flush()
				segments.append(("break", item.time))
			else:
				log.debug("الحكواتي: ignoring unsupported command %r" % (item,))
		flush()
		return segments

	def speak(self, speechSequence):
		if self._shutdown:
			return
		segments = self._parse(speechSequence)
		if not segments:
			return
		if self._queue.qsize() > 60:
			# NVDA can queue faster than the voice speaks. Dropping the oldest
			# items keeps cancel responsive and stops the queue growing forever.
			_hakaLog("speak: the queue held %d items, the oldest were dropped" % (self._queue.qsize(),))
			try:
				while self._queue.qsize() > 30:
					self._queue.get_nowait()
			except queue.Empty:
				pass
		self._queue.put((self._generation, segments))

	def cancel(self):
		"""Stop right now. NVDA calls this before it loads another voice, so it
		must never raise: an exception here makes the whole switch fail."""
		try:
			self._generation += 1
		except Exception:
			pass
		try:
			while True:
				self._queue.get_nowait()
		except queue.Empty:
			pass
		except Exception:
			pass
		try:
			player = getattr(self, "_player", None)
			if player is not None:
				player.stop()
		except Exception:
			_hakaLog("FAILED: cancel: the player would not stop", _sys.exc_info()[1])

	def pause(self, switch):
		if getattr(self, "_player", None):
			try:
				self._player.pause(switch)
			except Exception:
				log.debugWarning("الحكواتي: pause failed", exc_info=True)

	def terminate(self):
		"""Let go of everything, quickly, and never raise.

		NVDA calls cancel() then terminate() on the old voice before it loads the
		new one. If either of them raises, the switch dies and the user has to
		restart NVDA to change voices. Every step is guarded for that reason.
		"""
		_hakaLog("stop: NVDA is closing the voice, letting go of everything")
		self._shutdown = True
		try:
			self._generation += 1
		except Exception:
			pass
		try:
			self._queue.put(None)
		except Exception:
			pass
		try:
			if self._idleTimer is not None:
				self._idleTimer.cancel()
		except Exception:
			pass
		self._idleTimer = None
		try:
			if getattr(self, "_player", None) is not None:
				self._player.close()
		except Exception:
			_hakaLog("FAILED: stop: the player would not close", _sys.exc_info()[1])
		self._player = None
		try:
			# The worker is a daemon thread: wait a moment for it, never for long.
			worker = getattr(self, "_worker", None)
			if worker is not None and worker.is_alive():
				worker.join(0.3)
		except Exception:
			pass
		try:
			# Engines are shared with the voice manager, so they are only let go
			# of here, not closed.
			self._engine = None
		except Exception:
			pass
		try:
			super().terminate()
		except Exception:
			_hakaLog("FAILED: stop: NVDA's base class raised while closing", _sys.exc_info()[1])
		_hakaLog("stop: the voice was closed, NVDA can pick another one")

	# ----- worker -----

	def _workerLoop(self):
		while not self._shutdown:
			try:
				item = self._queue.get(timeout=0.2)
			except queue.Empty:
				continue
			if item is None:
				return
			generation, segments = item
			if generation != self._generation:
				continue
			try:
				# The engine is started here, never on NVDA's own thread, so a
				# slow start can never freeze the screen reader.
				if self._engine is None:
					# A start may already be running in the background (right
					# after the voice was switched). Wait for it, so the first
					# phrase is read with the voice the user picked instead of
					# being read by the fallback voice.
					deadline = time.time() + 3.0
					while (
						self._engine is None
						and getattr(self, "_warming", False)
						and not self._shutdown
						and time.time() < deadline
					):
						time.sleep(0.05)
					if self._engine is None:
						now = time.time()
						if now - getattr(self, "_lastForceEnsure", 0.0) > 30.0:
							self._lastForceEnsure = now
							self._ensureEngine(force=True)
				self._speakSegments(generation, segments)
			except Exception:
				_hakaLog("FAILED: worker: speaking raised", _sys.exc_info()[1])
				log.error("الحكواتي: speaking failed", exc_info=True)
			if generation == self._generation:
				try:
					synthDoneSpeaking.notify(synth=self)
				except Exception:
					log.debugWarning("الحكواتي: done notification failed", exc_info=True)
				self._scheduleIdle()


	def _bytesPerSec(self):
		return int(self._sampleRate() * self._pitchFactor()) * 2

	def _speakSegments(self, generation, segments):
		self._pendingBytes = 0
		started = time.time()
		firstAudio = [None]
		for segment in segments:
			if generation != self._generation or self._shutdown:
				return
			kind = segment[0]
			if self._engine is not None and getattr(self, "_silentSince", None) is not None:
				# The engine came back at some point: the old silence clock is
				# not evidence of anything any more.
				self._silentPhrases = 0
				self._silentSince = None
			if kind == "index":
				try:
					synthIndexReached.notify(synth=self, index=segment[1])
				except Exception:
					log.debugWarning("الحكواتي: index notification failed", exc_info=True)
			elif kind == "break":
				silence = b"\x00" * int(self._bytesPerSec() * max(0, segment[1]) / 1000.0)
				self._feed(generation, silence)
			else:
				rawText = segment[1]
				text = _prepareText(rawText)
				language = segment[2] if len(segment) > 2 else None
				if not text:
					# Nothing but emoji: nothing to say, and no names either.
					continue
				if self._engine is None:
					# Nothing to speak with. The driver stays silent (it never
					# borrows another voice) and the reason is said once every
					# two minutes. Giving up is the last step: a slow machine can
					# be a few seconds away from a working voice, so the voice is
					# handed back only after several phrases in a row AND a wait,
					# never while the engine is still starting.
					now = time.time()
					if getattr(self, "_silentSince", None) is None:
						self._silentSince = now
					self._silentPhrases = getattr(self, "_silentPhrases", 0) + 1
					if (
						self._silentPhrases >= SILENT_PHRASES_BEFORE_GIVING_UP
						and now - self._silentSince >= SILENT_SECONDS_BEFORE_GIVING_UP
						and not getattr(self, "_warming", False)
					):
						_hakaLog(
							"speak: %d phrases and %.0f s with no audio, handing the voice back to NVDA (%s)"
							% (self._silentPhrases, now - self._silentSince, self._readyReason)
						)
						if self._handBackToNvda():
							continue
					if now - getattr(self, "_noticeAt", 0.0) > 120.0:
						self._noticeAt = now
						_hakaLog(
							"speak: not ready (%s), staying silent and saying why"
							% (self._readyReason,)
						)
						self._announceNotReady()
					continue
				# One voice for everything. Arabic, English and mixed text all go
				# to the selected Egyptian voice: the model switches between the
				# two languages inside one sentence by itself, and there is no
				# other voice to hand a run to.
				routed = [("piper", text, "single voice")]
				saidPlain = set()
				for engineName, chunk, reason in routed:
					if generation != self._generation or self._shutdown:
						return
					preview = chunk[:40].replace("\n", " ")
					_hakaLog("route: text=%r decided=%s voice=الحكواتي" % (preview, reason))
					# The text was already prepared above, dictionary included,
					# so it must not be prepared a second time here.
					pieces = _splitText(chunk, useDictionary=False)
					index = 0
					while index < len(pieces):
						piece = pieces[index]
						if generation != self._generation or self._shutdown:
							return
						pcm = self._engine.synthesizeStretched(piece)
						if not pcm and _hasDiacritics(piece):
							# The voice refuses some diacritized text (a lone
							# letter with a haraka, "ذَالٌ"): say the same words
							# without the diacritics, never with another voice.
							bare = _stripDiacritics(piece)
							if not bare.strip():
								# Nothing but diacritics: there is no word here.
								_hakaLog("speak: %r is only diacritics, nothing to say" % (piece[:12],))
								index += 1
								continue
							alt = None
							namePieces = _letterNamePieces(bare)
							if namePieces:
								alt = self._engine.synthesizeStretched(" ".join(namePieces))
							if not alt:
								alt = self._engine.synthesizeStretched(bare)
							if alt:
								pcm = alt
								_hakaLog(
									"speak: %r is silent with its diacritics, said it without them as %r"
									% (piece[:24], bare[:24])
								)
						if not pcm:
							# A short fragment can fail on its own and work inside
							# a longer phrase, so it is tried with its neighbour.
							merged, nextIndex = _mergeForward(pieces, index)
							if merged:
								pcm = self._engine.synthesizeStretched(merged)
								if pcm:
									_hakaLog(
										"speak: %r was silent alone, said it together with what follows"
										% (piece[:30],)
									)
									index = nextIndex
						if not pcm and rawText and rawText != text:
							# The word the user's dictionary put in cannot be said
							# by this voice, so the text as it was before the
							# dictionary is said instead. The piece is found by its
							# words, never by its position: the two texts are cut
							# into different numbers of pieces.
							plain = _prepareText(rawText, useDictionary=False)
							plainPieces = _splitText(plain, useDictionary=False)
							samePiece = _plainPieceFor(pieces, plainPieces, index)
							# One long dictionary word can fill several pieces:
							# the original word is said once, not once per piece.
							if samePiece and samePiece not in saidPlain:
								saidPlain.add(samePiece)
								alt = self._engine.synthesizeStretched(samePiece)
								if alt:
									pcm = alt
									_hakaLog(
										"speak: the dictionary form of %r is silent, said %r instead"
										% (piece[:24], samePiece[:24])
									)
						if not pcm:
							# Silence, never another voice: the word is skipped and
							# the log says exactly what the voice would not say.
							reason = getattr(self._engine, "lastError", "") or "no audio"
							_hakaLog(
								"speak: SILENT: the voice could not say %r (%s)%s"
								% (
									piece[:40],
									reason[:60],
									" [the text has diacritics]" if _hasDiacritics(piece) else "",
								)
							)
							index += 1
							continue
						if firstAudio[0] is None:
							firstAudio[0] = (time.time() - started) * 1000.0
							_hakaLog("speak: first audio after %.0f ms (%d chars)" % (firstAudio[0], len(text)))
						pcm = _trimSilence(pcm, self._sampleRate())
						self._feed(generation, _scaleVolume(pcm, self._volume))
						index += 1


	def _feed(self, generation, data):
		if not data or generation != self._generation or self._player is None:
			return
		try:
			self._player.feed(data)
			self._pendingBytes += len(data)
			# Audio came out: this phrase was not a failure. Silence is not
			# audio - a break of nothing but zero bytes used to clear the count.
			if data.count(b"\x00") != len(data):
				self._silentPhrases = 0
				self._silentSince = None
		except Exception:
			log.error("الحكواتي: feeding audio failed", exc_info=True)

	def _scheduleIdle(self):
		delay = self._pendingBytes / float(self._bytesPerSec()) + 0.35
		generation = self._generation
		if self._idleTimer is not None:
			self._idleTimer.cancel()
		timer = threading.Timer(delay, self._idleIfQuiet, args=(generation,))
		timer.daemon = True
		self._idleTimer = timer
		timer.start()

	def _idleIfQuiet(self, generation):
		if generation != self._generation or self._shutdown or self._player is None:
			return
		if not self._queue.empty():
			return
		try:
			self._player.idle()
		except Exception:
			log.debugWarning("الحكواتي: idle failed", exc_info=True)



try:
	_hakaLog("engine: egyptianDir=%s ready=%s voices=%s" % (
		egyptianDir(),
		egyptianReady(),
		", ".join(voice["id"] for voice in allVoices()) or "none",
	))
	_hakaLog("engine: python=%s os=%s nvda=%s" % (
		_sys.version.split()[0], os.name, _nvdaVersion,
	))
	_hakaLog("engine: the debug log is at %s" % (_logTargets()[0],))
	_hakaLog("check(): %s (False here means NVDA hides the synthesizer completely)" % SynthDriver.check())
	_hakaLog("settings: %s" % ", ".join(
		"%s (%s)" % (setting.id, type(setting).__name__) for setting in SynthDriver.supportedSettings
	))
except Exception as checkError:
	_hakaLog("FAILED: the engine self-check raised", checkError)





_hakaLog("ready: synthDrivers/piperArabic.py finished loading, SynthDriver defined")
