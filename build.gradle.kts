plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val baseUrl: String = (project.findProperty("AGRISPHERE_URL") as String?) ?: "http://10.0.2.2:5000"

android {
    namespace = "com.agrisphere.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.agrisphere.app"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "1.0"
        buildConfigField("String", "BASE_URL", "\"$baseUrl\"")
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    buildFeatures {
        buildConfig = true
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
    implementation("androidx.activity:activity-ktx:1.9.3")
}
