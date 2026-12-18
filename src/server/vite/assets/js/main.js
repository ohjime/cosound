import '../css/main.css';
import Alpine from 'alpinejs';
import htmx from 'htmx.org/dist/htmx.esm.js';
import { Observer } from 'tailwindcss-intersect';
import { cardDemo } from './card-demo.js';
import { layerCarousel } from './layer-carousel.js';
import { installExploreLayerLinks } from './explore-layer-links.js';
import { installSoundscapeBridge } from './soundscape-store.js';
import { installSoundSelectorGuard } from './sound-selector-guard.js';
import { trimTrack } from './trim-track.js';
import { voteDisplay } from './vote-display.js';
import { voteInfoTabs } from './vote-info-tabs.js';
import { installVoteNavigation } from './vote-navigation.js';
import { profileModalLayout } from './profile-modal-layout.js';
import { showResponsiveModal } from './responsive-modal.js';
import { installHomeTabMotion } from './home-tab-motion.js';
import './explore-fonts.js';

window.htmx = htmx;
window.Alpine = Alpine;
window.showCoSoundModal = showResponsiveModal;
installSoundscapeBridge();
installSoundSelectorGuard();
installExploreLayerLinks();
installVoteNavigation();
installHomeTabMotion();
// Components have to be registered before start(), or the elements that use
// them are already past initialisation by the time the name exists.
Alpine.data('cardDemo', () => cardDemo([], new URL('../images/nfc-flavor.png', import.meta.url).href));
Alpine.data('layerCarousel', layerCarousel);
Alpine.data('trimTrack', trimTrack);
Alpine.data('voteDisplay', voteDisplay);
Alpine.data('voteInfoTabs', voteInfoTabs);
Alpine.data('profileModalLayout', profileModalLayout);
// Alpine's $store is not reactive until the first store registration.
// Register before walking PLAYING, even on a direct visit or a cold bundle
// load. The async dashboard module replaces this with the actual room.
const dashboard = document.querySelector('[data-dashboard]');
if (dashboard) Alpine.store('soundLayers', { isRoom: false });
Alpine.start();

// Start the intersection observer for scroll animations
Observer.start();

if (dashboard) import('./dashboard/index.js');
