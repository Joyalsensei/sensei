plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.sensei.phone"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.sensei.phone"
        minSdk = 26
        targetSdk = 35
        // Bumped on every install-worthy change so the running copy is
        // identifiable: Settings -> Apps -> SENSEI shows this number, and the
        // app prints it on the first line of the transcript.
        versionCode = 32
        versionName = "0.32.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        viewBinding = true
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("com.google.android.material:material:1.12.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")

    // Plain-JVM unit tests (src/test): the recipe parser and the trigger rules
    // are deliberately Android-free so they can run without a device.
    testImplementation("junit:junit:4.13.2")
    // android.jar's org.json is a stub whose methods throw in unit tests; the
    // real implementation has to be on the test classpath for Recipe parsing.
    testImplementation("org.json:json:20240303")
}
