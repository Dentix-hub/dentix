# Add project specific ProGuard rules here.
# You can control the set of applied configuration files using the
# proguardFiles setting in build.gradle.
#
# For more details, see
#   http://developer.android.com/guide/developing/tools/proguard.html
#
# PR #391 M5 — the release build sets minifyEnabled true, so Capacitor's
# plugin bridge must be kept explicitly: R8 would otherwise strip or
# rename the @PluginMethod-annotated methods the bridge invokes by
# reflection, and the native plugins (incl. Preferences) would silently
# stop working in release builds.
-keepattributes *Annotation*
-keep class com.getcapacitor.** { *; }
-keepclassmembers class * {
    @com.getcapacitor.annotation.PluginMethod <methods>;
}
-keep class app.dentix.web.MainActivity { *; }

# If your project uses WebView with JS, uncomment the following
# and specify the fully qualified class name to the JavaScript interface
# class:
#-keepclassmembers class fqcn.of.javascript.interface.for.webview {
#   public *;
#}

# Uncomment this to preserve the line number information for
# debugging stack traces.
#-keepattributes SourceFile,LineNumberTable

# If you keep the line number information, uncomment this to
# hide the original source file name.
#-renamesourcefileattribute SourceFile
