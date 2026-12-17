pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        // Только unit-задача CI. Локальная сборка и публикация APK используют прежние источники.
        if (providers.environmentVariable("YULDASH_CI_CENTRAL_MIRROR").orNull == "true") {
            maven("https://maven-central.storage-download.googleapis.com/maven2")
        }
        mavenCentral()
    }
}

rootProject.name = "YuldashAndroid"
include(":app")

