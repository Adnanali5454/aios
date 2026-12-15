pluginManagement {
    repositories { google(); mavenCentral(); gradlePluginPortal() }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        maven("https://jitpack.io")   // com.github.gkonovalov.android-vad (Silero VAD, ONNX Runtime Mobile)
    }
}
rootProject.name = "AIOSEar"
include(":app")
