import sys
import warnings
import pytest
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

VALID_MODEL = "./resources/models/simple/valid_model.uvl"
NON_VALID_MODEL = "./resources/models/simple/invalid_model.uvl"

VALID_CONFIG = "./resources/configurations/valid_configuration.csvconf"
# Same configuration as VALID_CONFIG, expressed as an in-memory mapping. Config
# operations accept a path, a {feature: value} mapping, or a Configuration object.
VALID_CONFIG_DICT = {
    "eCommerce": True, "Server": True, "PHP": True, "v74": True, "Storage": True,
    "LOW": True, "Web": True, "Catalog": True, "Search": True, "BASIC": True,
    "Shopping": True, "Cart": True, "Payment": True, "PayPal": True,
    "Security": True, "HIGH": True,
}


def test_atomic_sets():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)
    expected_result = [
        [
            "Cart",
            "eCommerce",
            "Server",
            "Web",
            "Security",
            "Catalog",
            "v74",
            "Payment",
            "Shopping",
            "PHP",
            "Storage",
            "Search",
        ],
        ["LOW"],
        ["ENOUGH"],
        ["BASIC"],
        ["ADVANCED"],
        ["PayPal"],
        ["CreditCard"],
        ["Mobile"],
        ["HIGH"],
        ["STANDARD"],
        ["Backup"],
        ["Marketing"],
        ["SEO"],
        ["Socials"],
        ["Twitter"],
        ["Facebook"],
        ["YouTube"],
    ]

    # Act
    result = flamafm.atomic_sets().value

    # Assert if the size are the same (this is to speed up the test)
    assert len(result) == len(expected_result)


def test_average_branching_factor():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.average_branching_factor().value

    # Assert
    assert result == 2.45


def test_core_features():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)
    expected_result = [
        "eCommerce",
        "Server",
        "Web",
        "Catalog",
        "Search",
        "Shopping",
        "Security",
        "Cart",
        "Payment",
        "PHP",
        "Storage",
        "v74",
    ]
    # Act
    result = flamafm.core_features().value

    # Assert
    assert sorted(result) == sorted(expected_result)


def test_count_leafs():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.count_leafs().value

    # Assert
    assert result == 17


def test_estimated_number_of_configurations():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.estimated_number_of_configurations().value

    # Assert
    assert result == 1904


def test_feature_ancestors():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.feature_ancestors("v74").value

    # Assert
    assert result == ["PHP", "Server", "eCommerce"]


def test_leaf_features():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.leaf_features().value

    # Assert
    assert sorted(result) == sorted(
        [
            "v74",
            "LOW",
            "ENOUGH",
            "Catalog",
            "BASIC",
            "ADVANCED",
            "Cart",
            "PayPal",
            "CreditCard",
            "Mobile",
            "HIGH",
            "STANDARD",
            "Backup",
            "SEO",
            "Twitter",
            "Facebook",
            "YouTube",
        ]
    )


def test_maxdep():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.max_depth().value

    # Assert
    assert result == 4


def test_dead_features():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.dead_features().value

    # Assert
    assert sorted(result) == sorted([])


def test_false_optional_features():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.false_optional_features().value

    # Assert
    assert sorted(result) == sorted([])


def test_filter():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.filter(VALID_CONFIG).value

    # Assert
    assert len(result) == 68


def test_products_number():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.configurations_number().value

    # Assert
    assert result == 816


def test_products():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.configurations().value

    # Assert
    assert len(result) == 816


def test_commonality():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.commonality(VALID_CONFIG).value

    # Assert: 68 of the 816 configurations include the partial configuration
    assert abs(result - 68 / 816) < 1e-12


def test_valid_configuration():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.satisfiable_configuration(VALID_CONFIG, False).value

    # Assert
    assert result == True


def test_config_operations_accept_mapping():
    # Config operations accept an in-memory {feature: value} mapping and must
    # produce the same result as reading the equivalent configuration file.
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    assert flamafm.filter(VALID_CONFIG_DICT).value == flamafm.filter(VALID_CONFIG).value
    assert flamafm.satisfiable_configuration(VALID_CONFIG_DICT, False).value is True


def test_valid_product():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.satisfiable_configuration(VALID_CONFIG, True).value

    # Assert
    assert result == True


def test_valid():
    # Prepare
    flamafm = FLAMAFeatureModel(VALID_MODEL)

    # Act
    result = flamafm.satisfiable().value

    # Assert
    assert result == True
