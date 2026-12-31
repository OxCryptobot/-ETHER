from core.patterns import is_optional_vector_offline


def test_is_optional_vector_offline_basic():
    assert is_optional_vector_offline('') == False
    assert is_optional_vector_offline('a') == False


def test_is_optional_vector_offline_markers_present():
    assert is_optional_vector_offline('10061') == True
    assert is_optional_vector_offline('connection refused') == True
    assert is_optional_vector_offline('actively refused') == True
    assert is_optional_vector_offline('failed to establish') == True
    assert is_optional_vector_offline('connect call failed') == True
    assert is_optional_vector_offline('connection reset') == True
    assert is_optional_vector_offline('name or service not known') == True
    assert is_optional_vector_offline('nodename nor servname') == True
    assert is_optional_vector_offline('max retries exceeded') == True
    assert is_optional_vector_offline('qdrant') == True
    assert is_optional_vector_offline('httpconnectionpool') == True


def test_is_optional_vector_offline_markers_case_insensitive():
    assert is_optional_vector_offline('10061') == True
    assert is_optional_vector_offline('CONNECTION REFUSED') == True
    assert is_optional_vector_offline('Actively Refused') == True
    assert is_optional_vector_offline('Failed To Establish') == True
    assert is_optional_vector_offline('Connect Call Failed') == True
    assert is_optional_vector_offline('Connection Reset') == True
    assert is_optional_vector_offline('Name Or Service Not Known') == True
    assert is_optional_vector_offline('Nodename Nor Servname') == True
    assert is_optional_vector_offline('Max Retries Exceeded') == True
    assert is_optional_vector_offline('Qdrant') == True
    assert is_optional_vector_offline('HTTPConnectionPool') == True


def test_is_optional_vector_offline_markers_substring():
    assert is_optional_vector_offline('error 10061 here') == True
    assert is_optional_vector_offline('connection refused message') == True
    assert is_optional_vector_offline('actively refused connection') == True
    assert is_optional_vector_offline('failed to establish connection') == True
    assert is_optional_vector_offline('connect call failed error') == True
    assert is_optional_vector_offline('connection reset by peer') == True
    assert is_optional_vector_offline('name or service not known host') == True
    assert is_optional_vector_offline('nodename nor servname provided') == True
    assert is_optional_vector_offline('max retries exceeded with url') == True
    assert is_optional_vector_offline('qdrant error occurred') == True
    assert is_optional_vector_offline('httpconnectionpool timeout') == True


def test_is_optional_vector_offline_combined_markers():
    assert is_optional_vector_offline('10061 qdrant failed to establish') == True
    assert is_optional_vector_offline('connection refused max retries exceeded') == True
    assert is_optional_vector_offline('actively refused httpconnectionpool') == True


def test_is_optional_vector_offline_no_match():
    assert is_optional_vector_offline('success') == False
