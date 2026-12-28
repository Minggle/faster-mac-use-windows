class FasterMacUse < Formula
  include Language::Python::Virtualenv

  desc "Background browser and native macOS automation for AI agents"
  homepage "https://clifan.com/faster-mac-use/"
  url "https://files.pythonhosted.org/packages/22/b9/3d0914f15e396e8f24f50efd9f42df035e4decb0a7319fc9081157dd0a21/faster_mac_use-1.1.0.tar.gz"
  sha256 "432e4bbcbb7b566dfe0d251b986aa4c051e6dccbdf19703209e58b0fba30889f"
  license "AGPL-3.0-only"
  head "https://github.com/lifan-builds/faster-mac-use.git", branch: "main"

  depends_on :macos
  depends_on "python@3.12"

  resource "pycparser" do
    url "https://files.pythonhosted.org/packages/b6/ae/315bbeee126a769cbde43cf4908acb4b40408d8bf8bbf334dd7368d8dadf/pycparser-3.12-py3-none-any.whl", using: :nounzip
    sha256 "a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e"
  end

  resource "certifi" do
    url "https://files.pythonhosted.org/packages/6d/39/5eec3296860b94ac20bb8ed807725b88f6adfab3f343df592afd975f5f86/certifi-2026.11.20-py3-none-any.whl", using: :nounzip
    sha256 "7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f"
  end

  resource "cffi" do
    if Hardware::CPU.arm?
      url "https://files.pythonhosted.org/packages/54/7d/16e5a096677b5e313ca80cd5e5170efa3ea44624a82bb111925522da64b1/cffi-2.1.1-cp312-cp312-macosx_11_0_arm64.whl", using: :nounzip
      sha256 "f81b3b8f3d4e343550fa4baa0e479bba9f2d29ce9c2e9b51d1ce1718d7442fcf"
    else
      url "https://files.pythonhosted.org/packages/10/69/43965eccfdead3b9220015fd1320e117be8c6ed01a62ffab76eeb752f5d5/cffi-2.1.1-cp312-cp312-macosx_10_15_x86_64.whl", using: :nounzip
      sha256 "c8c69575568085ba0b1b10c0249d779a214aea6f6522e949a0fc9fb0fcb449d0"
    end
  end

  resource "curl-cffi" do
    if Hardware::CPU.arm?
      url "https://files.pythonhosted.org/packages/b7/09/f1ca35bf6b023a07c87392c766dbb031b0f97634574cac14048f407dfec8/curl_cffi-0.17.1-cp310-abi3-macosx_11_0_arm64.whl", using: :nounzip
      sha256 "0750e2108a9feb614ebeaadba304b864b7cc89a24dcccd1bafd61e6205c02805"
    else
      url "https://files.pythonhosted.org/packages/e7/5d/9a76b004dc00a7fbcf14f62afa4b86591f1058b5d842128b669dbc869132/curl_cffi-0.17.1-cp310-abi3-macosx_10_9_x86_64.whl", using: :nounzip
      sha256 "87f266ac4c7280a0f470309f22c83117ec6bab2f1b54c3bf328d8966f7be250c"
    end
  end

  resource "greenlet" do
    url "https://files.pythonhosted.org/packages/72/18/3fc6d951466ae9a2a688edcddde3b2e388da0a8244e0caf7117bbeb0eb95/greenlet-3.5.6-cp312-cp312-macosx_11_0_universal2.whl", using: :nounzip
    sha256 "a5876d0a60355af98d535c47f6cd6eb0f8a432396dab26845d380b92f8412422"
  end

  resource "idna" do
    url "https://files.pythonhosted.org/packages/30/a7/caf58945e4b58d65a2e1600a58874c054186ed409c4ea39de423a0862dcb/idna-3.22-py3-none-any.whl", using: :nounzip
    sha256 "31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4"
  end

  resource "playwright" do
    url "https://files.pythonhosted.org/packages/36/7e/4eee7678222104cddbc09582ac639675edac6247537554a8356ca52a08e3/playwright-1.66.0-py3-none-macosx_11_0_universal2.whl", using: :nounzip
    sha256 "48746d5da5a39902c83afb07e0cb800ce056cfcfeccf184f828114202f0e0594"
  end

  resource "pyyaml" do
    if Hardware::CPU.arm?
      url "https://files.pythonhosted.org/packages/c7/30/efaabf2d135d11f32cbd4752f3b7df0d592894ee3ca252bbba013a7d5891/pyyaml-6.0.4-cp312-cp312-macosx_11_0_arm64.whl", using: :nounzip
      sha256 "4d30c2f186612bd2f9f07c08a4c96721af59cfc8da3ec7cb27dfa2834e8bb019"
    else
      url "https://files.pythonhosted.org/packages/86/df/5aec8a8c65e4c11fab31b55d53029d8013e5ccfcf409c20f8175e3e267c7/pyyaml-6.0.4-cp312-cp312-macosx_10_15_x86_64.whl", using: :nounzip
      sha256 "1088ad740f50c13178dad16fbc2fa1f634c791d42c7009fdb390e38e5b90b788"
    end
  end

  def install
    system "swiftc", "-O", "src/fmu/native/fmu_ax.swift", "-o", "fmu-ax"
    bin.install "fmu-ax"
    venv = virtualenv_create(libexec, "python3.12")
    resources.each do |wheel|
      wheel.stage { venv.pip_install Pathname.pwd/wheel.downloader.basename }
    end
    venv.pip_install_and_link buildpath
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/fmu --version")
    system libexec/"bin/python", "-c", <<~PYTHON
      import curl_cffi
      from fmu.autofill_extract import normalize_target_origin
      assert normalize_target_origin("https://faß.example") == "https://xn--fa-hia.example"
    PYTHON
    assert_match "fmu doctor", shell_output("#{bin}/faster-mac-use --help")
    system bin/"fmu", "setup", "--all", "--home", testpath
    assert_path_exists testpath/".fmu/extension/manifest.json"
    ENV["FMU_HOME"] = testpath/".fmu"
    assert_equal 16, JSON.parse(shell_output("#{bin}/fmu site install --pack starter --json"))["count"]
    (testpath/".fmu/sites/api.example.com.yaml").write <<~YAML
      site: api-example-com
      domain: api.example.com
      actions:
        custom: {side_effect: read}
    YAML
    assert_match "custom", shell_output("#{bin}/fmu site show api-example-com --json")
  end
end
