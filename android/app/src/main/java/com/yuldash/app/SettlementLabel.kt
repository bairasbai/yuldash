package com.yuldash.app

internal fun foldSettlementLabel(value: String): String = value.trim().lowercase(java.util.Locale.ROOT).map {
    when (it) {
        'ё' -> 'е'; 'ә' -> 'а'; 'ө' -> 'о'; 'ү' -> 'у'; 'һ' -> 'х'; 'ҙ' -> 'з'
        'ҫ' -> 'с'; 'ң' -> 'н'; 'ғ' -> 'г'; 'ҡ' -> 'к'; else -> it
    }
}.joinToString("")

internal fun stripSettlementPrefix(value: String): String = value.trim()
    .replace(Regex("^(?:(?:д|дер|с|п|пос|пгт|г)\\.\\s*|(?:деревня|село|посёлок|поселок|пгт|аул)\\s+)", RegexOption.IGNORE_CASE), "")
    .trim()
