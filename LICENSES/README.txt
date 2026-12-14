التراخيص والمصادر — الحكواتي
============================

كل نص ترخيص في المجلد ده بيغطي مكوّن واحد أو أكتر، وده الجدول اللي بيربطهم:

Apache-2.0.txt
  موديل tiny-voca-neural-egyptian-code-switching (model.onnx)
  وكود code/arz_frontend و code/tiny_voca و code/dizione.
  المصدر: https://huggingface.co/oddadmix/tiny-voca-neural-egyptian-code-switching
  حقوق: oddadmix (Ahmed Wasfy)، وtiny-voca وdizione لـ Muhammed Nazeem.
  إحنا مش مغيرين الملفات دي.

GPL-3.0.txt
  فورك eSpeak NG بصوت القاهرة "arz": espeak-ng.exe وlibespeak-ng.dll
  وespeak-ng-data (ومعاها arz_dict).
  المصدر الكامل: https://github.com/espeak-ng/espeak-ng
  ومصدر الفورك (فرع arz-v2، 54,125,348 بايت،
  sha256 d6d1c6444acd0263b2aebcebf87fe516e3a8708fed012af8607ecb8044e9030f):
  https://huggingface.co/oddadmix/tiny-voca-neural-egyptian-code-switching/resolve/main/espeak-ng-arz.tar.gz
  (لينك طرف تالت وممكن يتغير؛ لو اتشال بنحط نسخة عندنا.)
  إحنا بنيناه من غير أي تعديل.

MIT-onnxruntime.txt + onnxruntime-ThirdPartyNotices.txt
  ONNX Runtime (pylibs/onnxruntime)، MIT، حقوق Microsoft.

BSD-3-numpy.txt
  NumPy 2.1.3 (pylibs/numpy)، BSD 3-Clause، حقوق NumPy Developers.

BSD-3-OpenBLAS.txt
  OpenBLAS (numpy.libs/scipy-openblas64)، BSD 3-Clause، حقوق OpenBLAS Project.

BSD-2-CMUdict.txt
  قاموس CMUdict المستخدم في بيانات النطق الإنجليزي، BSD 2-Clause،
  حقوق Carnegie Mellon University.

ملاحظات
-------
- المكوّنات دي كلها بتيجي جوه «حزمة الصوت المصري» اللي الإضافة بتنزّلها،
  مش جوه ملف الإضافة نفسه. ملف الإضافة من 0.9.32 مافيهوش أي بِنَري تالت.
- piper وlibtashkeel وeSpeak NG الستوك اتشالوا خلاص من 0.9.32.
- لو وزّعت الحزمة، لازم يبقى معاها المجلد ده كامل + مصدر eSpeak.
