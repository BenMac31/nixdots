plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.ben.telem"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.ben.telem"
        minSdk = 26
        targetSdk = 35
        versionCode = (System.getenv("TELEM_VERSION_CODE") ?: "1").toInt()
        versionName = System.getenv("TELEM_VERSION_NAME") ?: "1.0.0"
    }

    val ksPath = System.getenv("TELEM_KEYSTORE_PATH")
    val ksPass = System.getenv("TELEM_KEYSTORE_PASSWORD")
    val keyAlias = System.getenv("TELEM_KEY_ALIAS") ?: "telem"
    val keyPass = System.getenv("TELEM_KEY_PASSWORD") ?: ksPass

    signingConfigs {
        if (!ksPath.isNullOrBlank() && !ksPass.isNullOrBlank()) {
            create("release") {
                storeFile = file(ksPath)
                storePassword = ksPass
                this.keyAlias = keyAlias
                keyPassword = keyPass
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (!ksPath.isNullOrBlank() && !ksPass.isNullOrBlank()) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.work:work-runtime-ktx:2.10.0")
}
