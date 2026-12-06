# DENTIX Local Edition — Branch & Merge Rules / قواعد الفروع والدمج

## English

1. **Permanent branch:** `offline` is a permanent release branch for the Windows Local Edition.
2. **One-way merge direction:** Sync flows **only** `staging` -> `offline` (`git merge staging` on `offline`).
   - **NEVER** merge `offline` into `staging` or `main`.
3. **Where fixes go:**
   - SaaS / shared clinical or backend bugs are fixed in `staging` first, then merged into `offline`.
   - Sync `offline` with `staging` before every Windows installer build and roughly once a week.
4. **Release builds & tags:**
   - Official Windows installers are built **only** from annotated tags on `offline` matching `local-vX.Y.Z` (for example `local-v1.0.0`).
5. **Database schema & Alembic rules:**
   - **No new Alembic migrations on `offline`.** Schema changes happen on `staging` and arrive via `git merge staging`.
   - **Additive-first migrations:** Because every SaaS migration merged into `offline` also runs on clinic PCs during updates, migrations must remain additive-first (`ADD COLUMN ... NULL` or with server default). Any destructive change (`DROP COLUMN`, `DROP TABLE`, `RENAME`, type change, or `NOT NULL` without default) must span at least two releases and carry a `# LOCAL-SAFE: <reason>` comment.
   - Verify with `python local_edition/tools/check_migration_safety.py` before building an installer.

---

## العربية

1. **فرع دائم:** الفرع `offline` هو فرع دائم ومخصص للنسخة المحلية (Windows Local Edition).
2. **اتجاه الدمج أحادي:** التحديث يتم في اتجاه واحد فقط من `staging` إلى `offline` (عبر `git merge staging` أثناء الوقوف على فرع `offline`).
   - **ممنوع نهائياً** دمج `offline` في `staging` أو `main`.
3. **أين تُصلَح الأعطال:**
   - أي إصلاح يخص المنصة السحابية أو المنطق المشترك يتم على `staging` أولاً، ثم يُدمج في `offline`.
   - يُحدَّث فرع `offline` من `staging` قبل كل بناء لملف التثبيت (Installer) وبشكل أسبوعي تقريباً.
4. **بناء الإصدارات والوسوم (Tags):**
   - ملفات التثبيت الرسمية تُبنى فقط من وسوم موثّقة على فرع `offline` بصيغة `local-vX.Y.Z` (مثل `local-v1.0.0`).
5. **قواعد قاعدة البيانات و Alembic:**
   - **لا توجد هجرات (Alembic migrations) جديدة على فرع `offline`.** أي تعديل في بنية الجداول يتم عبر `staging` ويصل بالدمج.
   - **قاعدة الإضافة أولاً (Additive-first):** كل هجرة تُدمج من `staging` ستُنفّذ أيضاً على أجهزة العيادات عند التحديث. التعديلات الهدّامة (حذف عمود/جدول، إعادة تسمية، تغيير نوع عمود، أو فرض `NOT NULL` بدون قيمة افتراضية) يجب أن تتم على إصدارين متتاليين على الأقل وتُوثّق بتعليق `# LOCAL-SAFE: <السبب>`.
   - يجب تشغيل `python local_edition/tools/check_migration_safety.py` قبل كل بناء للمُثبّت.
