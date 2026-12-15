plugins {
    id("com.android.application") version "9.4.1" apply false
    id("org.jetbrains.kotlin.android") version "2.4.20" apply false   // pins the KGP used by AGP's built-in Kotlin
    id("org.jetbrains.kotlin.plugin.compose") version "2.4.20" apply false
}
