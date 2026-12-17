pluginManagement {
    repositories {
        google()
        // Gradle разрешает classpath плагинов отдельно от библиотек приложения.
        if (providers.environmentVariable("YULDASH_CI_CENTRAL_MIRROR").orNull == "true") {
            maven("https://maven-central.storage-download.googleapis.com/maven2")
        }
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        // Флаг включён только в проверках Android на CI.
        if (providers.environmentVariable("YULDASH_CI_CENTRAL_MIRROR").orNull == "true") {
            maven("https://maven-central.storage-download.googleapis.com/maven2")
        }
        mavenCentral()
    }
}

rootProject.name = "YuldashAndroid"
include(":app")

