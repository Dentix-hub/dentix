<!-- CLASSIFICATION: ACTIVE -->
# T010 — قبول ربط ظهور المساعد بالإتاحة الفعلية

```text
Task / Slice: T010 / A02
Reviewer / Date: Codex / 2026-11-13
Reviewed execution base: 499c5d89d2e1f10185162aaa9f778175e220db9a
Reviewed execution head: a7931912eff84de9abe5e90ba04e2a8371b0efc8
Execution checkout / branch: /home/ubuntu/dentix-ai-assistant-a02 / feat/ai-assistant-a02-contracts
Reviewed planning head: df7b03d87f3b4376ad04de18b49895f60e576885
Outcome: ACCEPTED — T010 entitlement mapping scope
Review / task status: DONE
```

## تغطية القبول

طابقت مصدر الخادم: CapabilityKey.AI_INSIGHTS قيمته ai_insights، وbuild_tenant_entitlement_diagnostics يعيد capabilities بهذه المفاتيح وcapacities.ai.is_enabled، ويغلف endpoint settings/entitlements التشخيص في StandardResponse.data. تعتمد fixtures الجديدة الشكل نفسه في الحقول المستهلكة، وليس fixture uppercase وحده.

يشتق tenant.store ظهور AI_ASSISTANT من effective_allowed === true وis_enabled === true معًا. المفتاح canonical له الأولوية حتى إذا كان null أو مرفوضًا، ولا يتجاوزه uppercase. يظل fallback للاسم القديم عند غياب المفتاح canonical حفاظًا على التوافق القائم، لكنه يحتاج الشرطين الصريحين؛ غياب كلا المفتاحين أو capacity لا يتيح المساعد. لا تمنح professional أو enterprise أو premium إتاحة AI قبل snapshot. يمسح fetchTenant حالة entitlements السابقة عند فشل الجلب، ولا يحتفظ بحصة قديمة حين يعود إلى الحالة غير الموثقة.

لم يحتج Layout تعديلًا؛ ما زال عرض AIChat مرتبطًا بـhasFeature('AI_ASSISTANT'). اختبارات Layout الفعلية مع store/hook تثبت ظهور زر Toggle assistant للمسموح واختفاءه للمرفوض أو المعطل أو المجهول أو عند فشل snapshot. حافظ اختبار AIChatQuota على assertions الحصة والتأكيد عند نفادها. لا تعديل باقات أو منح قدرات أخرى أو تغيير backend/schema/CI.

Findings: لا ملاحظات مانعة متبقية ضمن نطاق T010.

## تحقق المراجع المنفذ فعليًا

- من frontend: `npm test -- src/tests/tenantStore.test.js src/features/ai/AIChatQuota.test.jsx src/tests/layoutAIAssistantVisibility.test.jsx src/tests/pr10CommercialFrontendConsistency.test.jsx src/tests/layoutDataPolicy.test.js src/utils/aiResponseFormatter.test.js src/tests/AuthProvider.test.jsx src/tests/AuthProvider.loginLifecycle.test.jsx src/tests/apiClient.sessionMismatch.test.js` — **exit 0؛ 9 files / 51 tests passed، 0 failed، 0 skipped**. هذا تشغيل مستهدف واحد يشمل الحد الأدنى؛ لم أكرر الملفات الثلاثة منفصلة بعده.
- `./node_modules/.bin/eslint src/store/tenant.store.js src/tests/tenantStore.test.js src/features/ai/AIChatQuota.test.jsx src/tests/layoutAIAssistantVisibility.test.jsx --max-warnings 0` — **exit 0**.
- تجربة Node مستقلة على مصدر المتجر الفعلي مقارنة بنسخة git show 499c5d89، مع Zustand الفعلي وحد API/logger مصطنع فقط — **exit 0**: أعادت إنتاج canonical allowed الذي يفشل في النسخة السابقة وينجح في الجديدة، وprofessional دون snapshot الذي يتيح المساعد سابقًا ويُرفض حاليًا. جُربت 36 تركيبة من true/false/undefined/null/string/number للشرطين؛ لا يتيح إلا true المنطقي لكليهما. قارنت features الأخرى بين النسختين في التركيبات نفسها فبقيت مطابقة. اختبرت snapshot null/فارغًا وcanonical null مع legacy allowed، والتوافق القديم الصحيح، ثم snapshot مسموحًا يتبعه فشل fetchTenant فأصبحت إتاحة AI false وentitlements null. لا تعديل لملفات runtime أو الاختبارات بواسطة المراجع.
- `git diff --check 499c5d89 HEAD` في التنفيذ و`git diff --check 25b1ee9a HEAD` في التخطيط — **exit 0**. `git diff --exit-code 04cfaf0c HEAD -- backend/ai backend/schemas backend/services frontend` على التخطيط — **exit 0 ومخرج فارغ**. الوثائق المتزامنة متطابقة وحالتا العمل نظيفتان قبل توثيق المراجعة.
- `git bundle verify /home/ubuntu/dentix-t010-a02-ai-visibility.bundle` و`git bundle list-heads ...` — **exit 0**؛ a7931912 للتنفيذ وdf7b03d8 للتخطيط، مع prerequisite 04cfaf0c. لا provider أو ASR أو DB مستضاف أو تنزيل dependencies ضمن مراجعة T010.

## مطابقة نهاية A02 وحدود القبول

راجعت تغطية بطاقات A02 التراكمية ومصفوفة الملفات المتغيرة مقابل 8cb47506: T007 للتعريفات والعقود والـaliases ورفض extensions غير المعتمدة، T008 لحراس الخادم والسياسة، T009 لصدق واتساب والتوثيق، وT010 لإتاحة الزر. مراجع القبول الخاصة بـT007/T008/T009 موجودة، ورؤوسها المقبولة أسلاف head الحالي. قارنت backend الحالي بـ600a78ef المقبول في T009 ولم توجد أي فروق؛ لا حاجة لإعادة بوابة backend ناجحة لم يتغير كودها. لذلك لم أعد تشغيل pytest أو سكربتات PostgreSQL في مراجعة T010، ولم أعتبر رقم Flash المعلن 38 PASS نتيجة تشغيل جديدة للمراجع. frontend formatter الخاص بـT009 ضمن التشغيل الحالي.

اكتملت بطاقات A02 محليًا، دون إلغاء بوابات A01 الناقصة أو تحويل الفحوص السابقة إلى قبول إصدار. تبقى شهادة Free/privacy الفعلية وجدوى الصوت والاحتفاظ التشغيلية بحالاتها المسجلة، ومراجعة الخطة التراكمية الأقوى قبل main وCI واختبار المالك عند التفويض. لا PR أو رفع أو دمج أو نشر ضمن هذا القبول. لا يدعي هذا التقرير اختبار متصفح يدوي أو RLS/تزامن PostgreSQL.

Next eligible task: T011 / A03؛ التخزين والجداول وعزل المالك فقط، دون API كتابة أو تشغيل حفظ محادثات حي قبل متطلبات التشفير والاحتفاظ. افحص أي عمل A03 سابق أولًا، ثم تابع على فرع A03 مخصص مشتق من A02 المقبول مع حفظ فرع A02 وحزمته. لا بدء تلقائي.
