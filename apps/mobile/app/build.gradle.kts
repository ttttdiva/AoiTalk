import groovy.json.JsonSlurper
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

val releaseInfo = JsonSlurper().parse(rootProject.file("release.json")) as Map<*, *>
val deployedCertificate = releaseInfo["certificateSha256"] as String
require(releaseInfo["applicationId"] == "com.aoitalk.mobile")

val validateReleaseIdentity = tasks.register("validateReleaseIdentity") {
    doLast {
        check(deployedCertificate.matches(Regex("[a-f0-9]{64}"))) {
            "配布用の署名証明書を確認してください。"
        }
    }
}

val repository = rootProject.file("../..").canonicalFile
val runtime = repository.resolve("resources/seethrough-rig/runtime")
val stageScript = repository.resolve("scripts/stage_mobile_runtime.py")
val rigAssets = layout.buildDirectory.dir("generated/assets/rig")
val waveAssets = layout.buildDirectory.dir("generated/assets/wave")
val stageRig = tasks.register<Exec>("stageRig") {
    inputs.dir(runtime)
    inputs.file(runtime.parentFile.resolve("release.json"))
    inputs.file(stageScript)
    outputs.dir(rigAssets)
    val python = providers.environmentVariable("AOITALK_RELEASE_PYTHON")
        .orElse(providers.environmentVariable("LOCAL_CHECK_PYTHON"))
        .orElse(sequenceOf("venv/Scripts/python.exe", "venv/bin/python")
            .map { repository.resolve(it) }.firstOrNull { it.isFile }?.absolutePath ?: "python")
    val destination = rigAssets.get().asFile
    workingDir(repository)
    commandLine(python.get(), "-B", stageScript.absolutePath, "--source-root", runtime.absolutePath,
        "--build-root", destination.absolutePath)
    doFirst { destination.mkdirs() }
}
val stageChatWave = tasks.register<Exec>("stageChatWave") {
    val exporter = rootProject.file("scripts/export-chat-wave.mjs")
    inputs.dir(repository.resolve("resources/chat-background"))
    inputs.file(exporter)
    val output = waveAssets.get().file("chat/wave.json").asFile
    outputs.file(output)
    workingDir(repository)
    commandLine("node", exporter.absolutePath, output.absolutePath)
    doFirst { output.parentFile.mkdirs() }
}

// The life tab shares its pictures with the Web client; its script is built by `pnpm build:life-webview`.
val lifeAssets = layout.buildDirectory.dir("generated/assets/life")
val stageLife = tasks.register<Sync>("stageLife") {
    from(repository.resolve("apps/web/src/features/companion/living/assets")) { include("*.webp") }
    into(lifeAssets.map { it.dir("life/art") })
}

// Tool names and labels for answer progress are shared verbatim with the Web client.
val graphAssets = layout.buildDirectory.dir("generated/assets/graph")
val stageGraph = tasks.register<Sync>("stageGraph") {
    from(repository.resolve("shared/kohaku")) { include("graph.js", "graph.css", "LICENSE.txt") }
    into(graphAssets.map { it.dir("kohaku") })
}

val stepsAssets = layout.buildDirectory.dir("generated/assets/steps")
val stageChatSteps = tasks.register<Sync>("stageChatSteps") {
    from(repository.resolve("apps/web/src/features/chat")) { include("steps.json") }
    into(stepsAssets.map { it.dir("chat") })
}

android {
    if (providers.gradleProperty("companionFront").orNull == "true") {
        val front = repository.resolve("temp/companion-front")
        require(front.resolve("front/index.html").isFile) { "Run scripts/stage_companion_front.mjs first" }
        sourceSets.getByName("debug").assets.srcDir(front)
    }
    sourceSets.getByName("main").assets.srcDirs(rigAssets, waveAssets, lifeAssets, stepsAssets, graphAssets)
    // The signed package verifier compares each native engine to its original Maven AAR bytes.
    packaging.jniLibs.keepDebugSymbols += "**/libquickjs.so"
    sourceSets.getByName("test").resources.apply { srcDir(repository.resolve("tests/fixtures")); include("chat_rules.json") }
    namespace = "com.aoitalk.mobile"
    compileSdk = 36
    defaultConfig {
        applicationId = releaseInfo["applicationId"] as String
        minSdk = 28
        targetSdk = 36
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        versionCode = releaseInfo["versionCode"] as Int
        versionName = releaseInfo["versionName"] as String
        buildConfigField("String", "SIGNER_SHA256", "\"" + deployedCertificate + "\"")
    }
    buildTypes {
        debug {
            applicationIdSuffix = ".workspace"
            versionNameSuffix = "-workspace"
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // The isolated distribution step signs the unsigned APK.
            signingConfig = null
        }
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

tasks.named("preBuild").configure { dependsOn(stageRig, stageChatWave, stageLife, stageChatSteps, stageGraph) }

tasks.matching { it.name in setOf("packageRelease", "assembleRelease") }
    .configureEach { dependsOn(validateReleaseIdentity) }

kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }

dependencies {
    implementation(platform("androidx.compose:compose-bom:2026.02.00"))
    implementation("androidx.activity:activity-compose:1.12.4")
    implementation("io.github.dokar3:quickjs-kt:1.0.3")
    implementation("androidx.core:core-splashscreen:1.2.0")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.navigation3:navigation3-ui:1.0.1")
    implementation("androidx.navigation3:navigation3-runtime:1.0.1")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.9.4")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.9.4")
    implementation("androidx.lifecycle:lifecycle-viewmodel:2.9.4")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("androidx.webkit:webkit:1.12.1")
    implementation("org.bouncycastle:bcprov-jdk15to18:1.87")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20180813")
}
