//! Announce this app's dedicated adapter credential through Supervisor discovery.

use ha_app_kit_runtime::ProxyPolicy;

pub use ha_app_kit_runtime::DiscoveryError;

#[derive(Clone)]
pub struct Supervisor(ha_app_kit_runtime::Supervisor);

impl Supervisor {
    pub fn from_environment() -> Result<Option<Self>, DiscoveryError> {
        Ok(
            ha_app_kit_runtime::Supervisor::from_environment(
                "utilities",
                ProxyPolicy::Environment,
            )?
            .map(Self),
        )
    }

    pub async fn announce(&self, integration_token: &str) -> Result<(), DiscoveryError> {
        self.0.announce(integration_token).await
    }
}
