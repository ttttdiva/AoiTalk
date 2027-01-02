# scripts/verify_mobile_apk.ps1 checks the installed updater entry point after shrinking.
-keep class com.aoitalk.mobile.MobileUpdater { *; }
-keep class androidx.core.content.FileProvider { *; }
