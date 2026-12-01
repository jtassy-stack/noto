// Prototype only: an Android library module to drop into a scratch app
// (Android Studio > New project > import module). Not built by CI.
plugins {
    id("com.android.library")
    kotlin("android")
    kotlin("plugin.serialization")
}

android {
    namespace = "fr.noto.messaging"
    compileSdk = 36
    defaultConfig { minSdk = 26 } // Android 8: every phone a 6e pupil is likely to get
}

dependencies {
    // Same Rust core as Element X Android (matrix-rust-sdk via UniFFI).
    // Released with the same date tags as the Swift package; pin exactly.
    implementation("org.matrix.rustcomponents:sdk-android:26.11.23")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.9.0")
    implementation("com.squareup.okhttp3:okhttp:5.1.0")
}
