plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

android {
    namespace = "app.bob.companion"
    compileSdk {
        version = release(37) {
            minorApiLevel = 1
        }
    }
    buildToolsVersion = "36.0.0"

    defaultConfig {
        applicationId = "app.bob.companion"
        minSdk = 31
        targetSdk = 36
        versionCode = 18
        versionName = "0.6.1"
    }

    buildTypes {
        debug { ndk.abiFilters.addAll(listOf("arm64-v8a", "x86_64")) }
        release {
            ndk.abiFilters.add("arm64-v8a")
            isMinifyEnabled = false
        }
    }

    packaging.resources.excludes += listOf("linux*/**", "darwin*/**", "win32*/**", "com/sun/jna/*-*/*")

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    sourceSets["main"].assets.directories.add("../licenses")

    buildFeatures {
        compose = true
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation("androidx.webkit:webkit:1.12.1")
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.navigation.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)
    implementation(libs.okhttp)
    for (artifact in listOf("iroh", "iroh-android")) {
        implementation("computer.iroh:$artifact:2.0.0") { exclude(group = "net.java.dev.jna", module = "jna") }
    }
    implementation("net.java.dev.jna:jna:5.17.0@aar")
    implementation("com.google.zxing:core:3.5.3")
    for (artifact in listOf("camera-camera2", "camera-lifecycle", "camera-view")) {
        implementation("androidx.camera:$artifact:1.5.2")
    }
    implementation(libs.kotlinx.serialization.json)

    debugImplementation(libs.androidx.compose.ui.tooling)

    testImplementation(libs.junit)
}
